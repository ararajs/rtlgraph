"""Unit tests (stdlib unittest).  Run:  python -m unittest discover -s tests"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from rtlgraph.expr import dim_size, evaluate, show, to_int, typed  # noqa: E402
from rtlgraph.filelist import parse_args  # noqa: E402
from rtlgraph.generate import GENERATORS, Generator  # noqa: E402
from rtlgraph.lexer import lex  # noqa: E402
from rtlgraph.preproc import Preprocessor  # noqa: E402
from rtlgraph.project import Design  # noqa: E402
from rtlgraph.view import instance_pins, nets_of  # noqa: E402

EXAMPLES = os.path.join(ROOT, "examples")
TRICKY = os.path.join(HERE, "data", "tricky.sv")


def design(args, forced=None):
    d = Design(parse_args(args, base=EXAMPLES))
    if forced:
        d.forced.update(forced)
    d.build()
    return d


def preprocess(text, defines=None, forced=None):
    macros = {}
    pp = Preprocessor(macros, forced or {}, [], {})
    return pp.run("mem.sv", lex(text)), macros


class LexerTests(unittest.TestCase):
    def test_tokens_and_lines(self):
        toks = lex("module m; // c\n/* a\nb */ wire [7:0] x = 8'hFF; endmodule")
        kinds = [(k, s) for k, s, _ in toks]
        self.assertIn(("num", "8'hFF"), kinds)
        self.assertEqual(toks[-1][2], 3)  # endmodule on line 3

    def test_attributes_dropped_but_star_kept(self):
        toks = [s for _, s, _ in lex("(* keep *) always @(*) x = 1;")]
        self.assertNotIn("keep", toks)
        self.assertEqual(toks[:5], ["always", "@", "(", "*", ")"])

    def test_escaped_identifier(self):
        toks = lex(r"CELL \u_reg[0]  (.A(\n[3] ));")
        self.assertEqual(toks[1], ("id", r"\u_reg[0]", 1))


class PreprocTests(unittest.TestCase):
    def test_ifdef_elsif_else(self):
        src = "`define B\n`ifdef A a `elsif B b `else c `endif"
        res, _ = preprocess(src)
        self.assertEqual([t[1] for t in res.tokens], ["b"])
        self.assertEqual(res.ctxs[res.tokens[0][3]][1], "!A && B")

    def test_macro_args_paste_and_default(self):
        src = "`define M(t, n=x) t u_``n (.a(n));\n`M(cell, q)\n`M(cell2,)"
        res, _ = preprocess(src)
        text = " ".join(t[1] for t in res.tokens)
        self.assertIn("cell u_q ( . a ( q ) ) ;", text)
        self.assertIn("cell2 u_x", text)

    def test_forced_overrides_source(self):
        res, macros = preprocess("`define A\n`ifdef A yes `else no `endif", forced={"A": None})
        self.assertEqual([t[1] for t in res.tokens], ["no"])
        self.assertNotIn("A", macros)

    def test_sv2023_ifdef_expression(self):
        res, _ = preprocess("`define A\n`ifdef (A && !B) ok `endif")
        self.assertEqual([t[1] for t in res.tokens], ["ok"])


class ExampleDesignTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = design(["-f", "files.f"])

    def test_no_warnings_and_top(self):
        self.assertEqual(self.d.warnings, [])
        self.assertEqual([u.name for u in self.d.tops()], ["soc_top"])

    def test_ports_widths_and_struct(self):
        d = self.d
        u = d.units["soc_top"]
        env = d.param_env(u)
        widths = dict((p.name, d.port_width(u, p, env)) for p in u.ports)
        self.assertEqual(widths["req"], 50)   # 2 + 16 + 32
        self.assertEqual(widths["rsp"], 33)
        self.assertEqual(widths["din"], 32)
        self.assertEqual(u.port("dbg_trig").cond, "HAS_DEBUG")

    def test_interface_ports_and_kinds(self):
        d = self.d
        bus = d.units["req_engine"].port("bus")
        self.assertTrue(bus.is_interface)
        self.assertEqual((bus.dtype, bus.modport), ("simple_bus_if", "master"))
        kinds = dict((i.name, d.inst_kind(i)) for i in d.units["soc_top"].instances)
        self.assertEqual(kinds["u_bus"], "interface")
        self.assertEqual(kinds["u_and"], "gate")
        self.assertEqual(kinds["u_mux"], "udp")
        self.assertEqual(d.units["simple_bus_if"].modports["slave"][-2], ("output", "ready"))

    def test_instance_params_and_pins(self):
        d = self.d
        top = d.units["soc_top"]
        fifo = [i for i in top.instances if i.name == "u_fifo"][0]
        child, kind, pins = instance_pins(d, fifo, d.param_env(top))
        pw = dict((p.name, p.width) for p in pins)
        self.assertEqual(pw["wdata"], 32)     # WIDTH overridden to `DATA_W
        self.assertEqual(pw["count"], 6)      # $clog2(32)+1
        self.assertEqual(dict((p.name, p.expr) for p in pins)["pop"], "!empty")

    def test_non_ansi(self):
        u = self.d.units["legacy_sync"]
        self.assertFalse(u.ansi)
        self.assertEqual([(p.direction, p.name) for p in u.ports],
                         [("input", "clk"), ("input", "d"), ("output", "q"), ("output", "q_n")])

    def test_define_toggle_reparses_only_dependent_files(self):
        d = design(["-f", "files.f"])
        d.forced["HAS_DEBUG"] = None
        stats = d.build()
        self.assertIsNone(d.units["soc_top"].port("dbg_trig"))
        self.assertNotIn("u_dbg", [i.name for i in d.units["soc_top"].instances])
        self.assertGreaterEqual(stats["reused"], 5)
        d.forced.pop("HAS_DEBUG")
        d.build()
        self.assertIsNotNone(d.units["soc_top"].port("dbg_trig"))

    def test_internal_logic(self):
        d = self.d
        fifo = d.units["sync_fifo"].logic
        ff = [l for l in fifo if l.kind == "ff"][0]
        self.assertEqual(set(ff.writes), {"wp", "rp", "count", "mem"})
        self.assertEqual(ff.clocks, ("clk", "rst_n"))
        self.assertIn("wdata", ff.reads)
        rd = [l for l in fifo if l.writes == ("rdata",)][0]
        self.assertEqual((rd.kind, rd.sel), ("pass", ("rp",)))   # drawn as a mux cloud
        kinds = sorted(l.kind for l in d.units["req_engine"].logic)
        self.assertEqual(kinds, ["const", "ff", "pass", "pass", "pass", "pass"])
        top = dict((l.label, l) for l in d.units["soc_top"].logic)
        self.assertEqual(top["p_din_q"].writes, ("din_q",))
        self.assertEqual(top["assign"].reads, ("full", "empty"))
        legacy = d.units["legacy_sync"].logic
        self.assertEqual([l.kind for l in legacy], ["ff", "pass"])   # always @(posedge clk)

    def test_defines_table(self):
        rows = dict((r["name"], r) for r in self.d.defines_table())
        self.assertTrue(rows["SOC_DEFINES_SVH"]["guard"])
        self.assertEqual(rows["DATA_W"]["value"], "32")
        self.assertEqual(len(rows["HAS_DEBUG"]["tested"]), 2)


class TrickyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = design([TRICKY])

    def test_ports_and_conditions(self):
        u = self.d.units["tricky_top"]
        names = [p.name for p in u.ports]
        self.assertEqual(names, ["clk", "rst", "a", "w_in", "w_out", "neither", "pad", "s"])
        self.assertEqual(u.port("neither").cond, "!EXTRA_PORTS && !OTHER")
        self.assertEqual(u.port("a").unpacked, ["[N]"])
        d2 = design([TRICKY], {"OTHER": ""})
        self.assertIn("other", [p.name for p in d2.units["tricky_top"].ports])

    def test_generate_and_instances(self):
        u = self.d.units["tricky_top"]
        insts = dict((i.name, i) for i in u.instances)
        self.assertEqual(insts["u_leaf_big"].gen, "g_big")
        self.assertEqual(insts["u_leaf"].gen, "g_arr[*]")   # for-loop body
        self.assertEqual(insts["u_case_wide"].gen, "g_wide")
        self.assertIn("u_inst0", insts)              # from a macro with `` pasting
        self.assertEqual(insts["u_arr"].array, "[3:0]")
        self.assertEqual(insts["b1"].type_name, "bufif1")
        self.assertIn(r"\u_reg[0]", insts)
        # the only complaints are the two cells this file deliberately leaves undefined
        self.assertEqual(sorted(self.d.undefined), ["CELL_X1", r"\esc$name[0]"])
        self.assertEqual(len(self.d.warnings), 2)

    def test_type_parameter_width(self):
        d = self.d
        u = d.units["tricky_top"]
        big = [i for i in u.instances if i.name == "u_leaf_big"][0]
        _, _, pins = instance_pins(d, big, d.param_env(u))
        self.assertEqual([p.width for p in pins], [8, 8])

    def test_package_types(self):
        d = self.d
        widths = dict((t.name, d.typedef_width(t)) for t in d.packages["tricky_pkg"].typedefs)
        self.assertEqual(widths, {"byte_t": 8, "word_t": 16, "word_u": 16})


class ExprTests(unittest.TestCase):
    def test_eval(self):
        env = {"W": 8, "D": 32}
        self.assertEqual(evaluate("W*2-1", env), 15)
        self.assertEqual(evaluate("$clog2(D)", env), 5)
        self.assertEqual(evaluate("D > 16 ? 4 : 2", env), 4)
        self.assertEqual(dim_size("[W-1:0]", env), 8)
        self.assertEqual(dim_size("[0:D-1]", env), 32)
        self.assertEqual(dim_size("[3]", env), 3)
        self.assertIsNone(evaluate("X+1", env))

    def test_systemverilog_arithmetic(self):
        env = {"W": 8, "NEG": -3, "R": 4.0, "EN": 0}
        for text, want in (
                ("7/2", 3), ("-7/2", -3), ("7/-2", -3), ("-7%3", -1), ("7%-3", 1), ("10/4.0", 2.5), ("10/R", 2.5),
                ("-2**2", 4), ("NEG**2", 9), ("2**-1", 0), ("2.0**-1", 0.5), ("2**3**2", 64),
                ("!EN == 1", 1), ("6 & 3 == 3", 0), ("1 | 2 == 3", 1), ("3 && 5", 1), ("1 << 2 + 1", 8), ("5 > 3 > 2", 0),
                ("(EN ? W : 1) - 1", 0), ("EN ? 1 : W > 4 ? 2 : 3", 2), ("1 ? W : NOPE", 8),
                ("0 && NOPE", 0), ("1 || NOPE", 1), ("~|EN", 1), ("$clog2(W) + $clog2(9)", 7),
                ("1/0", None), ("1.0/0", None), ("NOPE && 1", None), ("5.5 % 2", None), ("(1", None), ("1 2", None),
                ("2**2000000", None)):
            got = evaluate(text, env)
            self.assertEqual((got, type(got)), (want, type(want)), text)

    def test_reals_become_integers(self):
        env = {"R": 7.6}
        for dim, want in (("[R-1:0]", 8), ("[7.4999999999:0]", 8), ("[2.5:0]", 4), ("[7.9999999999-1:0]", 8),
                          ("[1 ? 7 : 3 : 0]", 8), ("[(0 ? 7 : 3):0]", 4), ("[$]", None), ("[]", None)):
            self.assertEqual(dim_size(dim, env), want, dim)
        self.assertEqual([to_int(v) for v in (0.5, -0.5, 1.4, -1.6, 0.49999999999999994)], [1, -1, 1, -2, 0])
        self.assertEqual([typed(2.5, "int"), typed(2, "real"), typed(2.5, "")], [3, 2.0, 2.5])
        self.assertEqual([show(0.1 + 0.2), show(4.0), show(7), show(2e-9)], ["0.3", "4.0", "7", "2e-09"])

    def test_nets(self):
        self.assertEqual(nets_of("{a, b[W-1:0], 2'b01}"), frozenset(("a", "b")))
        self.assertEqual(nets_of("u_bus.master"), frozenset(("u_bus",)))


class FilelistTests(unittest.TestCase):
    def test_filelist_options(self):
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, "inc"))
            open(os.path.join(tmp, "a.sv"), "w").close()
            with open(os.path.join(tmp, "x.f"), "w") as f:
                f.write("// comment\n+incdir+inc\n+define+FOO=3+BAR\n-y lib +libext+.sv\na.sv\n")
            src = parse_args(["-f", os.path.join(tmp, "x.f"), "-DBAZ"])
            self.assertEqual([os.path.basename(p) for p in src.files], ["a.sv"])
            self.assertEqual(src.defines, {"FOO": "3", "BAR": "", "BAZ": ""})
            self.assertTrue(src.incdirs[0].endswith("inc"))
            self.assertEqual(src.libext, [".sv"])
        finally:
            shutil.rmtree(tmp)


class FilelistPathTests(unittest.TestCase):
    """Relative paths in a .f resolve next to the filelist, wherever you run from."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.old_cwd = os.getcwd()
        for rel, text in (("proj/rtl/a.sv", "module a; endmodule\n"),
                          ("proj/rtl/sub/b.sv", "module b; endmodule\n"),
                          ("proj/rtl/glob/g1.sv", "module g1; endmodule\n"),
                          ("proj/rtl/glob/g2.sv", "module g2; endmodule\n")):
            p = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            with open(p, "w") as f:
                f.write(text)
        os.makedirs(os.path.join(self.tmp, "run"))
        self.fl = os.path.join(self.tmp, "proj", "flows", "sim", "rtl.f")
        os.makedirs(os.path.dirname(self.fl))
        with open(self.fl, "w") as f:
            f.write("// rtl list\n../../rtl/a.sv\n\"../../rtl/sub/b.sv\"\n../../rtl/glob/*.sv\n"
                    "/* a real comment */\n../../rtl/missing.sv\n$RTLGRAPH_NOT_SET/x.sv\n")

    def tearDown(self):
        os.chdir(self.old_cwd)
        shutil.rmtree(self.tmp)

    def test_relative_to_filelist_from_another_folder(self):
        os.chdir(os.path.join(self.tmp, "run"))
        src = parse_args(["-f", os.path.join("..", "proj", "flows", "sim", "rtl.f")])
        names = sorted(os.path.basename(f) for f in src.files)
        self.assertEqual(names, ["a.sv", "b.sv", "g1.sv", "g2.sv"])   # quoted path and glob too
        msgs = [w for w in src.warnings if "missing.sv" in w]
        self.assertEqual(len(msgs), 1)
        self.assertIn("rtl.f line 6", msgs[0])
        self.assertIn("looked next to the filelist", msgs[0])
        self.assertTrue(any("$RTLGRAPH_NOT_SET not set" in w for w in src.warnings))

    def test_falls_back_to_run_folder(self):
        cwd_rel = os.path.join(self.tmp, "cwd_list.f")
        with open(cwd_rel, "w") as f:
            f.write("proj/rtl/a.sv\n")        # written relative to where you run, not to the .f
        os.makedirs(os.path.join(self.tmp, "lists"))
        moved = os.path.join(self.tmp, "lists", "cwd_list.f")
        os.replace(cwd_rel, moved)
        os.chdir(self.tmp)
        src = parse_args(["-f", moved])
        self.assertEqual([os.path.basename(f) for f in src.files], ["a.sv"])

    @unittest.skipIf(os.name == "nt", "Windows resolves '..' as text, so this case can't happen there")
    def test_dotdot_after_symlinked_folder(self):
        # proj/flows is reached through a link; '../rtl' must be taken from the link's target
        real = os.path.join(self.tmp, "elsewhere", "flows")
        os.makedirs(real)
        os.symlink(os.path.join(self.tmp, "proj", "rtl"), os.path.join(self.tmp, "elsewhere", "rtl"))
        link = os.path.join(self.tmp, "linkdir")
        os.symlink(real, link)
        with open(os.path.join(real, "x.f"), "w") as f:
            f.write("../rtl/a.sv\n")
        src = parse_args(["-f", os.path.join(link, "x.f")])
        self.assertEqual(len(src.files), 1)
        self.assertTrue(os.path.isfile(src.files[0]), src.files[0])


class PackageConstantTests(unittest.TestCase):
    """Widths written with pkg::NAME, without importing the package."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        with open(os.path.join(self.tmp, "t.sv"), "w") as f:
            f.write("""
module top (input logic [cfg_pkg::W-1:0] a, input logic [cfg_pkg::SUM-1:0] s,
            input cfg_pkg::word_t w, input logic [cfg_pkg::B:0] e, input logic [no_pkg::W-1:0] n,
            input logic [cfg_pkg::MISSING-1:0] m);
  localparam int P = cfg_pkg::W > 4 ? cfg_pkg::W * 2 : 1;
  sub #(.N(cfg_pkg::W + 1)) u_sub (.d());
endmodule
module sub #(parameter int N = 1) (input logic [N-1:0] d); endmodule
package cfg_pkg;
  import mid_pkg::*;
  parameter int W = base_pkg::BYTES * 8;
  parameter int SUM = cfg_pkg::W + MID;
  typedef enum logic [1:0] { A, B = 2 } e_t;
  typedef logic [base_pkg::BYTES-1:0] word_t;
endpackage
package mid_pkg; import base_pkg::*; import other_pkg::*; parameter int MID = BYTES + OTHER; endpackage
package other_pkg; import base_pkg::*; parameter int OTHER = BYTES; endpackage
package base_pkg; parameter int BYTES = 4; endpackage
package loop_a; parameter int X = loop_b::Y; endpackage
package loop_b; parameter int Y = loop_a::X; endpackage
""")
        self.d = Design(parse_args([os.path.join(self.tmp, "t.sv")]))
        self.d.build()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_widths(self):
        u = self.d.units["top"]
        env = self.d.param_env(u)
        got = [self.d.port_width(u, p, env) for p in u.ports]
        self.assertEqual(got, [32, 40, 4, 3, None, None])
        self.assertEqual(env["P"], 64)

    def test_instance_override(self):
        u = self.d.units["top"]
        _, _, pins = instance_pins(self.d, u.instances[0], self.d.param_env(u))
        self.assertEqual(pins[0].width, 33)

    def test_packages_in_a_loop(self):
        self.assertNotIn("X", self.d.package_env("loop_a"))


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = design(["-f", "files.f"])

    def test_all_generators_run(self):
        for name in ("sync_fifo", "req_engine", "soc_top", "legacy_sync"):
            g = Generator(self.d, self.d.units[name])
            for k, _ in GENERATORS:
                out = g.generate(k)
                self.assertTrue(out.strip(), (name, k))

    def test_interface_refused_when_module_has_one(self):
        g = Generator(self.d, self.d.units["req_engine"])
        self.assertIn("already has interface ports", g.gen_intf())
        self.assertIn("bus_pkg::*, req_engine_pkg::*", g.gen_wire2struct())

    def test_struct_content(self):
        g = Generator(self.d, self.d.units["sync_fifo"])
        pkg = g.gen_pkg()
        self.assertIn("typedef struct packed {", pkg)
        self.assertIn("} sync_fifo_in_t;", pkg)
        self.assertIn("logic [WIDTH-1:0] rdata;", pkg)
        self.assertIn("localparam int AW = $clog2(DEPTH);", pkg)

    def test_single_struct_converters(self):
        g = Generator(self.d, self.d.units["sync_fifo"])
        t = g.generate("in_struct2wires")
        self.assertIn("module sync_fifo_in_struct2wires", t)
        self.assertIn("input  sync_fifo_in_t", t)
        self.assertIn("assign wdata = in_s.wdata;", t)
        self.assertNotIn("rdata", t)
        t = g.generate("out_wires2struct")
        self.assertIn("output sync_fifo_out_t", t)
        self.assertIn("assign out_s.rdata = rdata;", t)
        self.assertNotIn("wdata", t)
        self.assertEqual(g.filename("in_wires2struct"), "sync_fifo_in_wires2struct.sv")
        self.assertEqual(g.filename("out_struct2wires"), "sync_fifo_out_struct2wires.sv")

    def test_generated_code_lints_with_verilator(self):
        exe = shutil.which("verilator_bin") or shutil.which("verilator")
        if not exe:
            self.skipTest("verilator not installed")
        tmp = tempfile.mkdtemp()
        try:
            rtl = [os.path.join(EXAMPLES, "rtl", f) for f in (
                "bus_pkg.sv", "simple_bus_if.sv", "sync_fifo.sv", "req_engine.sv", "mem_slave.sv",
                "legacy_sync.v", "debug_unit.sv", "soc_top.sv")]
            gen = []
            for name in ("sync_fifo", "req_engine"):
                g = Generator(self.d, self.d.units[name])
                kinds = ["pkg", "wire2struct", "struct2wire", "struct_wrap", "in_struct2wires",
                         "in_wires2struct", "out_struct2wires", "out_wires2struct"]
                if not self.d.units[name].has_interface_ports():
                    kinds += ["intf", "wire2if", "if2wire", "if_wrap"]
                for k in kinds:
                    p = os.path.join(tmp, g.filename(k))
                    with open(p, "w") as f:
                        f.write(g.generate(k))
                    gen.append(p)
            cmd = [exe, "--lint-only", "-Wno-fatal", "-Wno-MULTITOP", "-Wno-DECLFILENAME",
                   "-I" + os.path.join(EXAMPLES, "rtl", "include")] + rtl + gen
            r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               universal_newlines=True)
            errors = [l for l in r.stdout.splitlines() if l.startswith("%Error")]
            self.assertEqual(errors, [], r.stdout)
        finally:
            shutil.rmtree(tmp)


class OrderTests(unittest.TestCase):
    """Results must not depend on the order files are read in."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, rel, text):
        p = os.path.join(self.tmp, rel)
        if not os.path.isdir(os.path.dirname(p)):
            os.makedirs(os.path.dirname(p))
        with open(p, "w") as f:
            f.write(text)
        return p

    def build(self, args, forced=None):
        d = Design(parse_args(args, base=self.tmp))
        d.forced.update(forced or {})
        d.build()
        return d

    def summary(self, d):
        out = {}
        for name, u in d.units.items():
            env = d.param_env(u)
            out[name] = ([(p.name, d.port_width(u, p, env)) for p in u.ports],
                         [(i.name, i.type_name) for i in u.instances])
        return out

    def test_example_design_any_order(self):
        src = parse_args(["-f", "files.f"], base=EXAMPLES)
        fwd = Design(src)
        fwd.build()
        rev_src = parse_args(["-f", "files.f"], base=EXAMPLES)
        rev_src.files.reverse()
        rev = Design(rev_src)
        rev.build()
        self.assertEqual(self.summary(fwd), self.summary(rev))

    def test_macro_used_before_define(self):
        top = self.write("top.sv", "module top (input logic [`W-1:0] a);\n  leaf #(.N(`W)) u (.a(a));\nendmodule\n")
        leaf = self.write("leaf.sv", "`define W 8\nmodule leaf #(parameter N=4) (input logic [N-1:0] a);\nendmodule\n")
        a = self.build([leaf, top])
        b = self.build([top, leaf])
        self.assertEqual(self.summary(a), self.summary(b))
        self.assertEqual(self.summary(b)["top"][0], [("a", 8)])
        self.assertTrue(any("`W used before its `define" in w[2] for w in b.warnings))
        self.assertEqual(b.stats["passes"], 2)
        again = b.build()                       # everything cached now
        self.assertEqual(again["reused"], again["files"])

    def test_ifdef_in_header_nobody_includes(self):
        self.write("cfg.svh", "`define USE_LEAF\n")
        self.write("core.sv", "module core;\n`ifdef USE_LEAF\n  leaf u_a ();\n`endif\nendmodule\n"
                              "module leaf; endmodule\n")
        d = self.build([self.tmp])
        self.assertEqual([i.name for i in d.units["core"].instances], ["u_a"])
        # a forced undef still wins
        d = self.build([self.tmp], {"USE_LEAF": None})
        self.assertEqual(d.units["core"].instances, [])
        self.assertTrue(any("switched off" in n for n in d.notes_for(d.units["core"])))

    def test_include_guard_not_borrowed(self):
        self.write("inc/defs.svh", "`ifndef DEFS_SVH\n`define DEFS_SVH\n`define W 4\n`endif\n")
        a = self.write("a.sv", '`include "defs.svh"\nmodule a (input logic [`W-1:0] x); endmodule\n')
        b = self.write("b.sv", '`include "defs.svh"\nmodule b (input logic [`W-1:0] x); endmodule\n')
        d = self.build([a, b, "+incdir+" + os.path.join(self.tmp, "inc")])
        env = {}
        self.assertEqual([d.port_width(d.units[m], d.units[m].ports[0], env) for m in ("a", "b")], [4, 4])
        self.assertEqual(d.warnings, [])

    def test_stub_loses_to_real_module(self):
        self.write("aa_stub.sv", "module core (input logic clk);\nendmodule\n")
        self.write("rtl/core.sv", "module core (input logic clk);\n  leaf u_a (.clk(clk));\nendmodule\n"
                                  "module leaf (input logic clk); endmodule\n")
        d = self.build([self.tmp])
        self.assertEqual([i.name for i in d.units["core"].instances], ["u_a"])
        self.assertTrue(any("defined 2 times" in w[2] for w in d.warnings))

    def test_skip_list(self):
        self.write("rtl/core.sv", "module core;\n  leaf u_a ();\n  vendor_ram u_ram ();\nendmodule\n"
                                  "module leaf; endmodule\n")
        self.write("rtl/core_old.sv", "module core;\n  leaf u_old ();\nendmodule\n")
        self.write("stubs/core_bb.sv", "module core; endmodule\n")
        self.write("tb/sub/tb.sv", "module tb; core dut (); endmodule\n")
        d = self.build([self.tmp])
        self.assertTrue(any("defined 3 times" in w[2] for w in d.warnings))
        self.write(".rtlgraphignore", "# comment\nstubs/\ntb/\n*_old.sv   # trailing comment\nmodule:vendor_*\n")
        d = self.build([self.tmp])
        self.assertEqual(sorted(os.path.basename(f) for f in d.src.files), ["core.sv"])
        self.assertEqual(d.duplicates, {})
        self.assertEqual(d.undefined, {})                     # vendor_ram skipped on purpose
        ram = [i for i in d.units["core"].instances if i.name == "u_ram"][0]
        self.assertEqual(d.inst_kind(ram), "skipped")
        self.assertTrue(any("not read because of" in w[2] for w in d.warnings))

    def test_skip_option_and_anchored_paths(self):
        a = self.write("rtl/a.sv", "module a; endmodule\n")
        self.write("rtl/old/a.sv", "module a; endmodule\n")
        lst = self.write("lists/my.skip", "../rtl/old/*.sv\n")
        d = self.build([os.path.join(self.tmp, "rtl"), "--skip", lst])
        self.assertEqual([os.path.normcase(f) for f in d.src.files], [os.path.normcase(os.path.normpath(a))])

    def test_runaway_macros_stop(self):
        # Each level doubles the text.  The first is a call without its closing bracket, whose
        # arguments run on into the next call.
        for text in ("`define M(t, n=x) t u_``n (.a(n))u_``n (.a(n));\n`M(cell, ;\n"
                     "`M(cell, module top (input logic a);\nendmodule\n",
                     "`define A `A `A ;\nmodule m; `A endmodule\n",
                     "`define P(x) `P(x``x)\nmodule m; `P(ab) endmodule\n"):
            d = self.build([self.write("runaway.sv", text)])
            self.assertEqual(sum("macro text too long" in w[2] for w in d.warnings), 1, text)
            self.assertLess(len(d.warnings), 5, text)

    def test_large_nested_macro_is_kept(self):
        d = self.build([self.write("big.sv", "`define W(x) x x x x x x x x x x\nmodule m;\n"
                                   "`W(`W(`W(`W(wire w;))))\nendmodule\n")])
        self.assertEqual(d.warnings, [])

    def test_macro_redefined_warning(self):
        self.write("inc/a.svh", "`define W 8\n")
        self.write("inc/b.svh", "`define W 16\n")
        self.write("w.sv", "module w (input logic [`W-1:0] d); endmodule\n")
        d = self.build([self.tmp])
        self.assertTrue(any("`W is defined 2 times with different values" in w[2] for w in d.warnings))

    def link_dir(self, target, link):
        """Symlink a folder; on Windows without the privilege use a junction."""
        try:
            os.symlink(target, link, target_is_directory=True)
            return True
        except (OSError, NotImplementedError):
            if os.name == "nt":
                r = subprocess.run(["cmd", "/c", "mklink", "/J", link, target],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                return r.returncode == 0
            return False

    def unlink_dir(self, link):
        if os.path.islink(link):
            os.unlink(link)
        elif os.name == "nt":
            subprocess.run(["cmd", "/c", "rmdir", link], stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_deep_folders_links_and_why(self):
        proj = os.path.join(self.tmp, "proj")
        self.write("proj/top.sv", "module top; deep u_d (); ip u_ip (); vs u_v (); endmodule\n")
        self.write("proj/a/b/c/d/e/f/deep.sv", "module deep; endmodule\n")
        self.write("proj/.hidden/h.sv", "module h; endmodule\n")
        self.write("proj/a/v.vs", "module vs; endmodule\n")
        self.write("shared/core/ip.sv", "module ip; endmodule\n")
        links = [os.path.join(proj, "a", "ip_link"), os.path.join(proj, "a", "b", "loop")]
        have_links = self.link_dir(os.path.join(self.tmp, "shared"), links[0]) and \
            self.link_dir(proj, links[1])
        try:
            d = self.build([proj, "+srcext+.vs"])
            names = [i.type_name for i in d.units["top"].instances]
            self.assertIn("deep", d.units)
            self.assertIn("vs", d.units)               # +srcext+ after the folder still counts
            if have_links:
                self.assertIn("ip", d.units)           # followed into the linked folder
                self.assertEqual(d.duplicates, {})     # the loop back to proj/ read nothing twice
            self.assertEqual(names, ["deep", "ip", "vs"])
            src = d.src
            self.assertTrue(src.explain(os.path.join(proj, "a/b/c/d/e/f/deep.sv")).startswith("read"))
            self.assertIn("starts with a dot", src.explain(os.path.join(proj, ".hidden/h.sv")))
            self.assertIn("not inside any folder", src.explain(os.path.join(self.tmp, "shared/core/ip.sv"))
                          if not have_links else "not inside any folder")
            self.assertIn("+srcext+", parse_args([proj]).explain(os.path.join(proj, "a/v.vs")))
        finally:
            for l in links:
                self.unlink_dir(l)

    def test_unreachable_parts_get_their_own_root(self):
        top = self.write("t.sv", """module top; endmodule
module rec #(parameter N = 2) ();
  if (N > 0) begin : g
    rec #(N - 1) u_r ();
  end
  b u_b ();
endmodule
module b; a u_a (); endmodule
module a; endmodule
module x; y u_y (); endmodule
module y; x u_x (); c u_c (); endmodule
module c; endmodule
interface my_if; d u_d (); endinterface
module d; endmodule
""")
        d = self.build([top])
        names = [u.name for u in d.tops()]
        self.assertEqual(names[0], "top")
        self.assertEqual(sorted(names[1:]), ["d", "rec", "y"])      # one root per unreached part
        self.assertIn("instantiates itself", d.top_reasons["rec"])
        self.assertIn("loop", d.top_reasons["y"])
        self.assertIn("interface my_if", d.top_reasons["d"])
        self.assertNotIn("a", names)                                 # reached through rec -> b
        self.assertNotIn("x", names)                                 # reached through y

    def test_include_in_the_middle_of_a_line(self):
        self.write("inc/olympus_inst.sv", ".WIDTH(32),\n.DEPTH(`DEPTH_VAL)\n")
        top = self.write("top.sv", """`define DEPTH_VAL 16
module top (input logic clk);
  olympus_apb_arb #( `include "olympus_inst.sv" ) u_arb  (
    .clk(clk)
  );
  arb2 #(`include "missing.svh") u_two (.clk(clk));
  leaf u_after (.clk(clk));
endmodule
module olympus_apb_arb #(parameter WIDTH = 8, DEPTH = 4) (input logic clk); endmodule
module arb2 (input logic clk); endmodule
module leaf (input logic clk); endmodule
""")
        d = self.build([top, "+incdir+" + os.path.join(self.tmp, "inc")])
        insts = dict((i.name, i) for i in d.units["top"].instances)
        self.assertEqual(sorted(insts), ["u_after", "u_arb", "u_two"])
        self.assertEqual(insts["u_arb"].params, [("WIDTH", "32"), ("DEPTH", "16")])
        self.assertEqual(d.check_instances(d.units["top"]), [])
        self.assertTrue(any("`include file not found: missing.svh" in w[2] for w in d.warnings))

    def test_cache_from_another_version_is_not_used(self):
        import rtlgraph.project as project
        top = self.write("t.sv", "module t; leaf u (); endmodule\nmodule leaf; endmodule\n")
        cdir = os.path.join(self.tmp, "cache")
        d = Design(parse_args([top]), cdir)
        d.build()
        again = Design(parse_args([top]), cdir)
        self.assertEqual(again.build()["reused"], 1)           # same version: cache used
        saved = project.CACHE_VERSION
        try:
            project.CACHE_VERSION = (saved[0], "older")          # pretend an older rtlgraph wrote it
            d = Design(parse_args([top]), cdir)
            d.build()
            project.CACHE_VERSION = saved
            fresh = Design(parse_args([top]), cdir)
            self.assertEqual(fresh.build()["reused"], 0)        # other version: parsed again
        finally:
            project.CACHE_VERSION = saved
        self.assertGreaterEqual(project.clear_disk_cache(cdir), 1)
        self.assertEqual([f for f in os.listdir(cdir) if f.startswith("parse_")], [])

    def test_undefined_module_flagged(self):
        top = self.write("top.sv", "module top;\n  ghost u_g ();\nendmodule\n")
        d = self.build([top])
        self.assertEqual(list(d.undefined), ["ghost"])
        self.assertTrue(any("no definition for module ghost" in w[2] for w in d.warnings))


class MissingInstanceTests(unittest.TestCase):
    """Every instance in the source should be read, or explained."""

    SRC = """module top (input logic clk, input logic rst_n, input logic [7:0] d, output logic [7:0] q);
  logic [7:0] a, b;
  `FF(a, d, clk, rst_n)
  leaf u_after_ff (.i(a), .o(b));
  `ASSERT(a_known, !$isunknown(a), clk, !rst_n)
  leaf u_after_assert (.i(b), .o(q));
  `define MK(n) leaf u_``n (.i(a), .o());
  `MK(m0)
  for (genvar k = 0; k < 4; k++) begin : g_k
    leaf u_loop (.i(a), .o());
  end
  for (genvar j = 0; j < 2; j++) leaf u_loop2 (.i(a), .o());
  cell u_cell (.i(a));
  bind leaf checker_m u_chk (.*);
  (* keep *) leaf
    #(.W(8))
    u_attr (.i(a), .o());
  leaf u_two_a (.i(a), .o()), u_two_b (.i(b), .o());
  property p; @(posedge clk) a |-> b; endproperty
  assert property (p);
`ifdef USE_EXTRA
  leaf u_extra (.i(a), .o());
`endif
  leaf u_last (.i(a), .o());
endmodule
module leaf #(parameter W = 8) (input logic [W-1:0] i, output logic [W-1:0] o); assign o = i; endmodule
module cell (input logic [7:0] i); endmodule
"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.path = os.path.join(cls.tmp, "top.sv")
        with open(cls.path, "w") as f:
            f.write(cls.SRC)
        cls.d = Design(parse_args([cls.path]))
        cls.d.build()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_all_instances_read(self):
        names = [i.name for i in self.d.units["top"].instances]
        self.assertEqual(names, ["u_after_ff", "u_after_assert", "u_m0", "u_loop", "u_loop2", "u_cell",
                                 "u_attr", "u_two_a", "u_two_b", "u_last"])

    def test_undefined_macro_calls_reported_not_instantiated(self):
        msgs = [w[2] for w in self.d.warnings]
        self.assertIn("undefined macro `FF(...) left out", msgs)
        self.assertNotIn("`FF", self.d.undefined)

    def test_loop_marker(self):
        gen = dict((i.name, i.gen) for i in self.d.units["top"].instances)
        self.assertEqual(gen["u_loop"], "g_k[*]")
        self.assertEqual(gen["u_loop2"], "for[*]")
        self.assertEqual(gen["u_last"], "")

    def test_check_explains_switched_off(self):
        miss = self.d.check_instances(self.d.units["top"])
        self.assertEqual([(m[2], m[3]) for m in miss], [("u_extra", "switched off: needs `USE_EXTRA")])
        self.assertEqual(miss[0][4], "leaf u_extra (.i(a), .o());")   # the source line itself

    def test_check_ignores_non_module_level_code(self):
        src = """module outer (input logic clk);
  leaf u_real (.i(clk));
  bind leaf
    checker_m u_chk (.*);
  module inner_m (input logic x);
    leaf u_in_inner (.i(x));
  endmodule
  inner_m u_inner (.x(clk));
  always_comb begin
    my_task some_arg (clk);
  end
  always @(posedge clk) my_task other_arg (clk);
  function automatic logic f(input logic a);
    return a;
  endfunction
  covergroup cg @(posedge clk);
    coverpoint clk;
  endgroup
  cg cg_inst = new();
  leaf u_last (.i(clk));
endmodule
module leaf (input logic i); endmodule
module checker_m (input logic i); endmodule
"""
        p = os.path.join(self.tmp, "fa.sv")
        with open(p, "w") as f:
            f.write(src)
        d = Design(parse_args([p]))
        d.build()
        self.assertEqual(d.check_instances(d.units["outer"]), [])
        self.assertIn("inner_m", d.units)                         # nested module is a unit
        self.assertEqual([i.name for i in d.units["inner_m"].instances], ["u_in_inner"])
        self.assertEqual(d.inst_kind(d.units["outer"].instances[1]), "module")


class HeadlessTests(unittest.TestCase):
    """Servers often have a Python without Tkinter, or no display."""

    def run_cli(self, args, block_tk=True, env_extra=None, fake_no_display=False):
        code = (
            "import sys\n"
            + ("sys.modules['tkinter'] = None\nsys.modules['_tkinter'] = None\n" if block_tk else "")
            + "sys.path.insert(0, %r)\n" % ROOT
            + ("import tkinter\n"
               "def _no(*a, **k): raise tkinter.TclError('no display name and no $DISPLAY')\n"
               "tkinter.Tk = _no\n" if fake_no_display else "")
            + "from rtlgraph.cli import main\n"
            "rc = main(%r)\n"
            "print('TK_LOADED=%%s' %% bool(sys.modules.get('tkinter')))\n"
            "sys.exit(rc)\n" % args)
        env = dict(os.environ)
        env.update(env_extra or {})
        r = subprocess.run([sys.executable, "-c", code], cwd=EXAMPLES, env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
        return r.returncode, r.stdout

    def test_falls_back_without_tkinter(self):
        rc, out = self.run_cli(["-f", "files.f", "--no-cache"])
        self.assertEqual(rc, 0, out)
        self.assertIn("Tkinter is not available", out)
        self.assertIn("|-- u_fifo : sync_fifo", out)

    def test_headless_never_imports_tkinter(self):
        rc, out = self.run_cli(["-f", "files.f", "--no-cache", "--headless"], block_tk=False)
        self.assertEqual(rc, 0, out)
        self.assertIn("TK_LOADED=False", out)
        rc, out = self.run_cli(["-f", "files.f", "--no-cache"], block_tk=False,
                               env_extra={"RTLGRAPH_HEADLESS": "1"})
        self.assertIn("TK_LOADED=False", out)

    def test_no_display_falls_back(self):
        try:
            import tkinter  # noqa: F401
        except ImportError:
            self.skipTest("no tkinter here to fake a missing display with")
        rc, out = self.run_cli(["-f", "files.f", "--no-cache"], block_tk=False, fake_no_display=True)
        self.assertEqual(rc, 0, out)
        self.assertIn("the window can't open", out)
        self.assertIn("soc_top", out)

    def test_detail(self):
        rc, out = self.run_cli(["-f", "files.f", "--no-cache", "--detail", "soc_top"])
        self.assertEqual(rc, 0, out)
        self.assertIn("u_fifo : sync_fifo #(WIDTH=32, DEPTH=32)", out)
        self.assertRegex(out, r"input\s+wdata\s+\[32\]\s+<- din")
        self.assertRegex(out, r"ff\s+p_din_q\s+clk, rst_n, busy, din -> din_q")


if __name__ == "__main__":
    unittest.main()
