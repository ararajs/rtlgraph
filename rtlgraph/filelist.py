"""Command-line / filelist (.f) handling in the style of VCS / Xcelium / Questa."""

import fnmatch
import glob
import os
import re

SOURCE_EXT = (".sv", ".v", ".svp", ".vp", ".vg", ".vo", ".svi", ".sva")
HEADER_EXT = (".svh", ".vh", ".h", ".inc", ".vinc")

SKIP_FILE = ".rtlgraphignore"

_ENV_RE = re.compile(r"\$\{(\w+)\}|\$\((\w+)\)|\$(\w+)")


def expand_env(s):
    def repl(m):
        name = m.group(1) or m.group(2) or m.group(3)
        return os.environ.get(name, m.group(0))
    return os.path.expanduser(_ENV_RE.sub(repl, s))


class SkipList(object):
    """Files, folders and modules not to read, from .rtlgraphignore files.

    One entry per line, '#' starts a comment.  Written like .gitignore, relative to
    the folder the list is in:
        stubs/            a folder (anywhere below)
        *_bb.v            a file name (anywhere below)
        rtl/old/*.sv      a path from the list's folder ('**' and '*' both cross '/')
        module:core_bb    a module name (globs allowed): not read, shown as a black box
    """

    def __init__(self):
        self.rules = []      # (base dir, pattern, dir_only, anchored)
        self.modules = []
        self.files = []      # lists loaded, in order

    def load(self, path):
        path = os.path.normpath(os.path.abspath(path))
        if path in self.files or not os.path.isfile(path):
            return False
        self.files.append(path)
        base = os.path.dirname(path)
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for raw in f:
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                m = re.match(r"module\s*[: ]\s*(\S+)$", line)
                if m:
                    self.modules.append(m.group(1))
                    continue
                dir_only = line.endswith("/")
                pat = line.rstrip("/")
                anchored = "/" in pat or line.startswith("/")
                if anchored:
                    # a path pattern: absolute, relative to this list's folder ('..' allowed)
                    full = os.path.normpath(os.path.join(base, pat.lstrip("/")))
                    pat = os.path.normcase(full).replace("\\", "/")
                self.rules.append((base, pat, dir_only, anchored))
        return True

    def matches(self, path, is_dir=False):
        if not self.rules:
            return False
        p = os.path.normpath(os.path.abspath(path))
        pn = os.path.normcase(p).replace("\\", "/")
        for base, pat, dir_only, anchored in self.rules:
            if anchored:
                cand = pn
                first = True
                while True:
                    if fnmatch.fnmatchcase(cand, pat) and not (dir_only and first and not is_dir):
                        return True
                    parent = cand.rsplit("/", 1)[0]
                    if parent == cand or not parent:
                        break
                    cand = parent
                    first = False
                continue
            try:
                rel = os.path.relpath(p, base)
            except ValueError:   # another drive
                continue
            if rel.startswith(".."):
                continue
            parts = rel.replace(os.sep, "/").split("/")
            last = len(parts) - 1
            for k, part in enumerate(parts):
                if fnmatch.fnmatch(part, pat):
                    if dir_only and k == last and not is_dir:
                        continue
                    return True
        return False

    def module_skipped(self, name):
        return any(fnmatch.fnmatchcase(name, g) for g in self.modules)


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
        self.skip = SkipList()
        self.skipped = []      # files left out because of the skip list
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
            if SKIP_FILE in files:
                self.skip.load(os.path.join(root, SKIP_FILE))
            keep = []
            for x in sorted(dirs):
                if x.startswith("."):
                    continue
                if self.skip.matches(os.path.join(root, x), is_dir=True):
                    self.skipped.append(os.path.normpath(os.path.join(root, x)) + os.sep)
                    continue
                keep.append(x)
            dirs[:] = keep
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


    def apply_skip(self):
        """Drop skipped files (rules from lists loaded after a file was added count too)."""
        def keep(lst):
            out = []
            for f in lst:
                if self.skip.matches(f):
                    if f not in self.skipped:
                        self.skipped.append(f)
                else:
                    out.append(f)
            return out
        self.files = keep(self.files)
        self.libfiles = keep(self.libfiles)
        self.headers = keep(self.headers)
        self._seen_set = None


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
    if depth == 0:
        src.skip.load(os.path.join(os.getcwd(), SKIP_FILE))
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
            src.skip.load(os.path.join(os.path.dirname(os.path.abspath(fl)), SKIP_FILE))
            parse_args(_tokens_of_filelist(fl), os.path.dirname(os.path.abspath(fl)), src, depth + 1)
            continue
        if a in ("--skip", "-skip") and nxt:
            sk = _resolve(nxt, base)
            if not src.skip.load(sk) and sk not in src.skip.files:
                src.warnings.append("skip list not found: %s" % nxt)
            i += 2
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
            src.skip.load(os.path.join(p, SKIP_FILE))
            src.add_dir(p)
        elif os.path.isfile(p):
            if p.lower().endswith(".f"):
                src.filelists.append(os.path.abspath(p))
                src.skip.load(os.path.join(os.path.dirname(os.path.abspath(p)), SKIP_FILE))
                parse_args(_tokens_of_filelist(p), os.path.dirname(os.path.abspath(p)), src, depth + 1)
            else:
                src.add_file(p)
        else:
            src.warnings.append("file not found: %s" % a)
        i += 1
    if depth == 0:
        src.apply_skip()
    return src
