"""Command line entry point.

    python -m rtlgraph [sources / filelist options] [rtlgraph options]

Source options are the usual simulator ones and can be mixed freely:
    file.sv dir/ -f files.f +incdir+dir -I dir +define+A=1 -D A=1 -y libdir -v lib.v +libext+.v

Without --tree/--ports/--detail/--gen/--defines the GUI opens.  With --headless (or the
environment variable RTLGRAPH_HEADLESS=1) Tkinter is never imported, and with no other
action the instance tree is printed.  If the window can't open (no Tkinter, no display)
the same happens automatically.
"""

import argparse
import json
import os
import sys

from . import GuiUnavailable, __version__
from .expr import show
from .filelist import parse_args
from .generate import GENERATORS, Generator
from .project import Design, clear_disk_cache, default_cache_dir
from .view import instance_pins, short_path


def _print_tree(d, name, prefix="", depth=0, max_depth=50, seen=None, out=sys.stdout):
    u = d.units.get(name)
    if u is None or depth > max_depth:
        return
    seen = seen or ()
    insts = u.instances
    for k, inst in enumerate(insts):
        last = k == len(insts) - 1
        kind = d.inst_kind(inst)
        tag = "" if kind == "module" else "  [%s]" % kind
        extra = ""
        if inst.cond:
            extra += "  `" + inst.cond
        if inst.gen:
            extra += "  gen:" + inst.gen
        out.write("%s%s %s%s : %s%s%s\n" % (prefix, "`--" if last else "|--", inst.name, inst.array,
                                           inst.type_name, tag, extra))
        if inst.type_name in seen:
            continue
        _print_tree(d, inst.type_name, prefix + ("    " if last else "|   "), depth + 1, max_depth,
                    seen + (name,), out)


def _print_ports(d, name, out=sys.stdout):
    u = d.unit(name)
    if u is None:
        out.write("no such module: %s\n" % name)
        return 1
    env = d.param_env(u)
    out.write("%s %s  (%s:%d)\n" % (u.kind, u.name, u.file, u.line))
    for p in u.params:
        out.write("  %-10s %-20s = %s%s\n" % (p.kind, p.name, p.value,
                                              ("   -> %s" % show(env[p.name])) if p.name in env else ""))
    for p in u.ports:
        w = d.port_width(u, p, env)
        out.write("  %-9s %-28s %-24s %s%s\n" % (
            p.direction or ("interface" if p.is_interface else "?"), p.type_text(), p.name,
            "" if w is None else "[%d bits]" % w, ("   `" + p.cond) if p.cond else ""))
    return 0


def _print_detail(d, name, out=sys.stdout):
    """Text version of the schematic: instances with every pin's connection, then
    the internal logic (assigns / always blocks)."""
    u = d.units.get(name)
    if u is None:
        out.write("no such module: %s\n" % name)
        return 1
    env = d.param_env(u)
    out.write("%s %s  (%s:%d)\n" % (u.kind, u.name, short_path(u.file), u.line))
    for n in d.notes_for(u):
        out.write("  note: %s\n" % n)
    if not u.instances:
        out.write("  no instances\n")
    for inst in u.instances:
        kind = d.inst_kind(inst)
        head = "  %s%s : %s" % (inst.name, inst.array, inst.type_name)
        if inst.params:
            head += " #(%s)" % ", ".join(("%s=%s" % (n, v)) if n else v for n, v in inst.params)
        if kind != "module":
            head += "  [%s]" % kind
        if inst.gen:
            head += "  gen:" + inst.gen
        if inst.cond:
            head += "  `" + inst.cond
        out.write(head + "\n")
        _child, _kind, pins = instance_pins(d, inst, env)
        if not pins:
            continue
        wn = max(len(p.name) for p in pins)
        for p in pins:
            w = p.width_label()
            if w.startswith("["):
                w = w[1:-1]
            arrow = {"input": "<-", "output": "->", "inout": "<>"}.get(p.direction, "--")
            out.write("      %-9s %-*s %-6s %s %s\n" % (
                p.direction, wn, p.name, ("[%s]" % w) if w else "", arrow,
                "(open)" if not p.expr else p.expr))
    if u.logic:
        skip = set(env)
        out.write("  internal logic:\n")
        for lg in u.logic:
            reads = [x for x in lg.reads if x not in skip]
            writes = [x for x in lg.writes if x not in skip]
            name = lg.label if lg.label not in ("assign",) else ""
            out.write("    %-7s %-12s %s -> %s%s   (line %d)\n" % (
                lg.kind, name, ", ".join(reads) or "-", ", ".join(writes) or "-",
                ("   clock: " + ", ".join(lg.clocks)) if lg.clocks else "", lg.line))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(
        prog="rtlgraph", allow_abbrev=False,
        description="SystemVerilog hierarchy viewer. Any argument not listed below is treated "
                    "as a source file, folder or simulator-style option (-f, +incdir+, +define+, "
                    "-I, -D, -y, -v, +libext+).")
    ap.add_argument("--version", action="version", version="rtlgraph " + __version__)
    ap.add_argument("--headless", "--no-gui", action="store_true",
                    help="never open the window (Tkinter is not imported); with no other "
                         "action, print the instance tree. Same as RTLGRAPH_HEADLESS=1")
    ap.add_argument("--top", help="module to show first")
    ap.add_argument("--session", help="open a saved session (.json)")
    ap.add_argument("--force", action="append", default=[], metavar="NAME[=VALUE]",
                    help="force a macro defined (overrides `define/`undef in the sources)")
    ap.add_argument("--undef", action="append", default=[], metavar="NAME",
                    help="force a macro undefined (overrides `define in the sources)")
    ap.add_argument("--tree", nargs="?", const="", metavar="TOP",
                    help="print the instance tree (of TOP or of every top module) and exit")
    ap.add_argument("--ports", metavar="MODULE", help="print parameters and ports and exit")
    ap.add_argument("--detail", metavar="MODULE",
                    help="print instances with each pin's connection, and the internal logic")
    ap.add_argument("--defines", action="store_true", help="list macros used by the design and exit")
    ap.add_argument("--why", action="append", default=[], metavar="FILE",
                    help="say whether FILE is read, and if not, why (skip rule, extension, "
                         "hidden folder, outside the scanned folders...)")
    ap.add_argument("--check", nargs="?", const="", metavar="MODULE",
                    help="scan the source of MODULE (or of every module) for lines that look like "
                         "instances but were not read, and say why")
    ap.add_argument("--gen", metavar="MODULE", help="generate structs/interface/helpers and exit")
    ap.add_argument("--what", default="all",
                    help="comma list for --gen: " + ",".join(k for k, _ in GENERATORS) + " (default all)")
    ap.add_argument("--prefix", help="name prefix for generated code (default: module name)")
    ap.add_argument("--out", default=".", help="output folder for --gen (default .)")
    ap.add_argument("--warnings", action="store_true", help="print parser warnings")
    ap.add_argument("--skip", action="append", default=[], metavar="FILE",
                    help="extra skip list (same format as .rtlgraphignore, which is read "
                         "automatically from the current folder and from scanned folders)")
    ap.add_argument("--no-cache", action="store_true",
                    help="do not read/write the parse cache in ~/.cache/rtlgraph")
    ap.add_argument("--clear-cache", action="store_true",
                    help="delete the parse cache in ~/.cache/rtlgraph (it is rebuilt on the next run)")
    opts, rest = ap.parse_known_args(argv)
    if opts.clear_cache:
        n = clear_disk_cache()
        sys.stderr.write("rtlgraph: removed %d cached parse file(s) from %s\n" % (n, default_cache_dir()))
        if not rest and not (opts.tree is not None or opts.ports or opts.defines or opts.gen
                             or opts.detail or opts.check is not None or opts.why or opts.headless):
            return 0
    for sk in opts.skip:            # handed on to the source parser
        rest += ["--skip", sk]

    headless = opts.headless or os.environ.get("RTLGRAPH_HEADLESS", "") not in ("", "0")
    batch = (opts.tree is not None or opts.ports or opts.defines or opts.gen or opts.detail
             or opts.check is not None or opts.why)
    if not batch and not headless:
        try:
            from .gui import run
            run(rest, opts.top, opts.session, not opts.no_cache, opts.force, opts.undef)
            return 0
        except ImportError as ex:
            why = "Tkinter is not available (%s)" % ex
        except GuiUnavailable as ex:
            why = "the window can't open (%s)" % ex
        sys.stderr.write("rtlgraph: %s; running headless. Use --tree/--ports/--detail/"
                         "--defines/--gen, or --headless to skip this check.\n" % why)
    if not batch:
        opts.tree = opts.top or ""

    if opts.session:
        with open(opts.session, "r", encoding="utf-8") as f:
            sess = json.load(f)
        if sess.get("cwd") and os.path.isdir(sess["cwd"]):
            os.chdir(sess["cwd"])
        rest = list(sess.get("args", [])) + rest
        for k, v in sess.get("forced", {}).items():
            if v is None:
                opts.undef.append(k)
            else:
                opts.force.append("%s=%s" % (k, v))

    src = parse_args(rest)
    if opts.why:
        for w in opts.why:
            print("%s: %s" % (w, src.explain(w)))
        if not (opts.tree is not None or opts.ports or opts.defines or opts.gen or opts.detail
                or opts.check is not None):
            return 0
    d = Design(src, None if opts.no_cache else default_cache_dir())
    for f in opts.force:
        k, _, v = f.partition("=")
        d.forced[k] = v
    for u in opts.undef:
        d.forced[u] = None
    stats = d.build()
    sys.stderr.write("rtlgraph: %d files, %d units, %d packages, %d warnings, %.2fs%s%s\n" % (
        stats["files"], stats["units"], stats["packages"], len(d.warnings), stats["seconds"],
        ", %d undefined modules" % stats["undefined"] if stats["undefined"] else "",
        "" if opts.warnings or not d.warnings else " (--warnings to list them)"))
    if opts.warnings:
        for f, line, msg in d.warnings:
            where = ("%s:%d: " % (short_path(f), line) if line else "%s: " % short_path(f)) if f else ""
            sys.stderr.write("  %s%s\n" % (where, msg))
    rc = 0
    if opts.tree is not None:
        tops = [opts.tree] if opts.tree else [u.name for u in d.tops()]
        reasons = getattr(d, "top_reasons", {}) if not opts.tree else {}
        for t in tops:
            if t not in d.units:
                print("no such module: %s" % t)
                rc = 1
                continue
            print(t + ("   [not under any top module: %s]" % reasons[t] if t in reasons else ""))
            _print_tree(d, t)
    if opts.ports:
        rc |= _print_ports(d, opts.ports)
    if opts.detail:
        rc |= _print_detail(d, opts.detail)
    if opts.check is not None:
        names = [opts.check] if opts.check else sorted(d.units)
        total = 0
        for name in names:
            u = d.units.get(name)
            if u is None:
                print("no such module: %s" % name)
                rc = 1
                continue
            miss = d.check_instances(u)
            total += len(miss)
            for (line, typ, inst, reason, text) in miss:
                print("%s:%d: %s %s (in %s) looks like an instance but isn't shown: %s\n    %s" % (
                    short_path(u.file), line, typ, inst, name, reason, text))
        print("%d possible missed instance(s) in %d module(s) checked" % (total, len(names)))
    if opts.defines:
        for r in d.defines_table():
            print("%-28s %-10s %-6s tested:%-3d %s" % (
                r["name"], r["state"], "guard" if r["guard"] else "", len(r["tested"]),
                r["value"].replace("\n", " ")[:60]))
    if opts.gen:
        u = d.units.get(opts.gen)
        if u is None:
            print("no such module: %s" % opts.gen)
            return 1
        g = Generator(d, u, opts.prefix)
        what = [k for k, _ in GENERATORS] if opts.what == "all" else opts.what.split(",")
        if not os.path.isdir(opts.out):
            os.makedirs(opts.out)
        for k in what:
            k = k.strip()
            p = os.path.join(opts.out, g.filename(k))
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(g.generate(k))
            print("wrote " + p)
    return rc


if __name__ == "__main__":
    sys.exit(main())
