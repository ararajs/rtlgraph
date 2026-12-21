"""Command line entry point.

    python -m rtlgraph [sources / filelist options] [rtlgraph options]

Source options are the usual simulator ones and can be mixed freely:
    file.sv dir/ -f files.f +incdir+dir -I dir +define+A=1 -D A=1 -y libdir -v lib.v +libext+.v

Without --tree/--ports/--gen/--defines the GUI opens.
"""

import argparse
import os
import sys

from . import __version__
from .filelist import parse_args
from .generate import GENERATORS, Generator
from .project import Design, default_cache_dir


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
                                              ("   -> %s" % env[p.name]) if p.name in env else ""))
    for p in u.ports:
        w = d.port_width(u, p, env)
        out.write("  %-9s %-28s %-24s %s%s\n" % (
            p.direction or ("interface" if p.is_interface else "?"), p.type_text(), p.name,
            "" if w is None else "[%d bits]" % w, ("   `" + p.cond) if p.cond else ""))
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    ap = argparse.ArgumentParser(
        prog="rtlgraph", allow_abbrev=False,
        description="SystemVerilog hierarchy viewer. Any argument not listed below is treated "
                    "as a source file, folder or simulator-style option (-f, +incdir+, +define+, "
                    "-I, -D, -y, -v, +libext+).")
    ap.add_argument("--version", action="version", version="rtlgraph " + __version__)
    ap.add_argument("--top", help="module to show first")
    ap.add_argument("--session", help="open a saved session (.json)")
    ap.add_argument("--force", action="append", default=[], metavar="NAME[=VALUE]",
                    help="force a macro defined (overrides `define/`undef in the sources)")
    ap.add_argument("--undef", action="append", default=[], metavar="NAME",
                    help="force a macro undefined (overrides `define in the sources)")
    ap.add_argument("--tree", nargs="?", const="", metavar="TOP",
                    help="print the instance tree (of TOP or of every top module) and exit")
    ap.add_argument("--ports", metavar="MODULE", help="print parameters and ports and exit")
    ap.add_argument("--defines", action="store_true", help="list macros used by the design and exit")
    ap.add_argument("--gen", metavar="MODULE", help="generate structs/interface/helpers and exit")
    ap.add_argument("--what", default="all",
                    help="comma list for --gen: " + ",".join(k for k, _ in GENERATORS) + " (default all)")
    ap.add_argument("--prefix", help="name prefix for generated code (default: module name)")
    ap.add_argument("--out", default=".", help="output folder for --gen (default .)")
    ap.add_argument("--warnings", action="store_true", help="print parser warnings")
    ap.add_argument("--no-cache", action="store_true",
                    help="do not read/write the parse cache in ~/.cache/rtlgraph")
    opts, rest = ap.parse_known_args(argv)

    batch = opts.tree is not None or opts.ports or opts.defines or opts.gen
    if not batch:
        from .gui import run
        run(rest, opts.top, opts.session, not opts.no_cache, opts.force, opts.undef)
        return 0

    src = parse_args(rest)
    d = Design(src, None if opts.no_cache else default_cache_dir())
    for f in opts.force:
        k, _, v = f.partition("=")
        d.forced[k] = v
    for u in opts.undef:
        d.forced[u] = None
    stats = d.build()
    sys.stderr.write("rtlgraph: %d files, %d units, %d packages, %d warnings, %.2fs\n" % (
        stats["files"], stats["units"], stats["packages"], len(d.warnings), stats["seconds"]))
    if opts.warnings:
        for f, line, msg in d.warnings:
            sys.stderr.write("  %s:%d: %s\n" % (f or "-", line, msg))
    rc = 0
    if opts.tree is not None:
        tops = [opts.tree] if opts.tree else [u.name for u in d.tops()]
        for t in tops:
            if t not in d.units:
                print("no such module: %s" % t)
                rc = 1
                continue
            print(t)
            _print_tree(d, t)
    if opts.ports:
        rc |= _print_ports(d, opts.ports)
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
