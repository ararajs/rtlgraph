"""Command-line / filelist (.f) handling in the style of VCS / Xcelium / Questa."""

import glob
import os
import re

SOURCE_EXT = (".sv", ".v", ".svp", ".vp", ".vg", ".vo", ".svi", ".sva")
HEADER_EXT = (".svh", ".vh", ".h", ".inc", ".vinc")

_ENV_RE = re.compile(r"\$\{(\w+)\}|\$\((\w+)\)|\$(\w+)")


def expand_env(s):
    def repl(m):
        name = m.group(1) or m.group(2) or m.group(3)
        return os.environ.get(name, m.group(0))
    return os.path.expanduser(_ENV_RE.sub(repl, s))


class SourceSet(object):
    def __init__(self):
        self.files = []
        self.incdirs = []
        self.defines = {}      # name -> value text ('' for plain define)
        self.libdirs = []
        self.libfiles = []
        self.libext = [".sv", ".v"]
        self.filelists = []
        self.headers = []      # headers found by folder scans (macro sources)
        self.warnings = []

    def add_file(self, path):
        p = os.path.normpath(os.path.abspath(path))
        if p not in self._seen():
            self.files.append(p)

    def _seen(self):
        s = getattr(self, "_seen_set", None)
        if s is None or len(s) != len(self.files):
            s = set(self.files)
            self._seen_set = s
        return s

    def add_incdir(self, d):
        d = os.path.normpath(os.path.abspath(d))
        if d not in self.incdirs:
            self.incdirs.append(d)

    def add_dir(self, d):
        """Scan a directory recursively for sources; header dirs become incdirs."""
        found = []
        for root, dirs, files in os.walk(d):
            dirs[:] = sorted(x for x in dirs if not x.startswith("."))
            has_hdr = False
            for f in sorted(files):
                low = f.lower()
                if low.endswith(SOURCE_EXT):
                    found.append(os.path.join(root, f))
                elif low.endswith(HEADER_EXT):
                    has_hdr = True
                    hp = os.path.normpath(os.path.abspath(os.path.join(root, f)))
                    if hp not in self.headers:
                        self.headers.append(hp)
            if has_hdr:
                self.add_incdir(root)
        self.add_incdir(d)
        # packages first so a human reading the file order sees them on top
        found.sort(key=lambda p: (0 if re.search(r"pkg|package", os.path.basename(p), re.I) else 1, p))
        for f in found:
            self.add_file(f)


def _resolve(path, base):
    path = expand_env(path)
    if os.path.isabs(path):
        return path
    cand = os.path.join(base, path)
    if os.path.exists(cand) or glob.has_magic(path):
        return cand
    if os.path.exists(path):
        return os.path.abspath(path)
    return cand


def _tokens_of_filelist(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    text = re.sub(r"/\*[\s\S]*?\*/", " ", text)
    out = []
    for line in text.splitlines():
        line = re.sub(r"(^|\s)(//|#).*$", "", line)
        out.extend(line.split())
    return out


def parse_args(args, base=None, src=None, depth=0):
    """Fill a SourceSet from command-line style args (files, dirs, options)."""
    if src is None:
        src = SourceSet()
    if base is None:
        base = os.getcwd()
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        nxt = args[i + 1] if i + 1 < n else None
        if a in ("-f", "-F", "-file") and nxt:
            fl = _resolve(nxt, base)
            i += 2
            if depth > 20 or not os.path.isfile(fl):
                src.warnings.append("filelist not found: %s" % nxt)
                continue
            src.filelists.append(os.path.abspath(fl))
            parse_args(_tokens_of_filelist(fl), os.path.dirname(os.path.abspath(fl)), src, depth + 1)
            continue
        if a.startswith("+incdir+"):
            for d in a[len("+incdir+"):].split("+"):
                if d:
                    src.add_incdir(_resolve(d, base))
            i += 1
            continue
        if a.startswith("+define+"):
            for d in a[len("+define+"):].split("+"):
                if d:
                    k, _, v = d.partition("=")
                    src.defines[k] = v
            i += 1
            continue
        if a.startswith("+libext+"):
            src.libext = [e for e in a[len("+libext+"):].split("+") if e]
            i += 1
            continue
        if a in ("-I", "-incdir") and nxt:
            src.add_incdir(_resolve(nxt, base))
            i += 2
            continue
        if a.startswith("-I") and len(a) > 2:
            src.add_incdir(_resolve(a[2:], base))
            i += 1
            continue
        if a in ("-D", "-define") and nxt:
            k, _, v = nxt.partition("=")
            src.defines[k] = v
            i += 2
            continue
        if a.startswith("-D") and len(a) > 2:
            k, _, v = a[2:].partition("=")
            src.defines[k] = v
            i += 1
            continue
        if a == "-y" and nxt:
            src.libdirs.append(os.path.abspath(_resolve(nxt, base)))
            i += 2
            continue
        if a == "-v" and nxt:
            src.libfiles.append(os.path.abspath(_resolve(nxt, base)))
            i += 2
            continue
        if a.startswith("-") or a.startswith("+"):
            # unknown tool option; options known to take a value skip it too
            if a in ("-timescale", "-top", "-l", "-o", "-work", "-lib", "-L", "-sv_lib",
                     "-sverilog_ext", "-Mdir", "-P", "-load", "-reflib", "-cm", "-ntb_opts"):
                i += 2
            else:
                i += 1
            continue
        p = _resolve(a, base)
        if glob.has_magic(p):
            for g in sorted(glob.glob(p)):
                if os.path.isdir(g):
                    src.add_dir(g)
                else:
                    src.add_file(g)
        elif os.path.isdir(p):
            src.add_dir(p)
        elif os.path.isfile(p):
            if p.lower().endswith(".f"):
                src.filelists.append(os.path.abspath(p))
                parse_args(_tokens_of_filelist(p), os.path.dirname(os.path.abspath(p)), src, depth + 1)
            else:
                src.add_file(p)
        else:
            src.warnings.append("file not found: %s" % a)
        i += 1
    return src
