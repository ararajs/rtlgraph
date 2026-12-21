"""Command-line / filelist (.f) handling in the style of VCS / Xcelium / Questa."""

import fnmatch
import glob
import os
import re

SOURCE_EXT = (".sv", ".v", ".svp", ".vp", ".vg", ".vo", ".svi", ".sva")
HEADER_EXT = (".svh", ".vh", ".h", ".inc", ".vinc")

SKIP_FILE = ".rtlgraphignore"

_ENV_RE = re.compile(r"\$\{(\w+)\}|\$\((\w+)\)|\$(\w+)")


def canon_path(path):
    """Absolute path to the file the OS really opens.  '..' after a symlinked folder
    means the parent of the link's *target*, so on POSIX such paths go through
    realpath; plain normpath would collapse '..' as text and point elsewhere."""
    p = os.path.abspath(path)          # (abspath also tidies '..' as text)
    if os.name != "nt" and ".." in path.replace("\\", "/").split("/"):
        p = os.path.realpath(os.path.join(os.getcwd(), path))
    return os.path.normpath(p)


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
                self.rules.append((base, pat, dir_only, anchored, line, path))
        return True

    def matches(self, path, is_dir=False):
        return self.rule_for(path, is_dir) is not None

    def rule_for(self, path, is_dir=False):
        """The rule that skips ``path`` as 'line' (from list), or None."""
        if not self.rules:
            return None
        p = os.path.normpath(os.path.abspath(path))
        pn = os.path.normcase(p).replace("\\", "/")
        for base, pat, dir_only, anchored, text, lst in self.rules:
            hit = False
            if anchored:
                cand = pn
                first = True
                while True:
                    if fnmatch.fnmatchcase(cand, pat) and not (dir_only and first and not is_dir):
                        hit = True
                        break
                    parent = cand.rsplit("/", 1)[0]
                    if parent == cand or not parent:
                        break
                    cand = parent
                    first = False
            else:
                try:
                    rel = os.path.relpath(p, base)
                except ValueError:   # another drive
                    continue
                if rel.startswith(".."):
                    continue
                parts = rel.replace(os.sep, "/").split("/")
                last = len(parts) - 1
                for k, part in enumerate(parts):
                    if fnmatch.fnmatch(part, pat) and not (dir_only and k == last and not is_dir):
                        hit = True
                        break
            if hit:
                return "'%s' in %s" % (text, lst)
        return None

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
        self.src_ext = list(SOURCE_EXT)   # +srcext+ adds more, for folder scans
        self.scanned = []      # folders given to scan
        self.warnings = []

    def add_file(self, path):
        p = canon_path(path)
        real = os.path.normcase(os.path.realpath(p))
        seen = self._seen()
        if real not in seen:       # the same file reached through a link counts once
            self.files.append(p)
            seen.add(real)

    def _seen(self):
        s = getattr(self, "_seen_set", None)
        if s is None:
            s = set(os.path.normcase(os.path.realpath(f)) for f in self.files)
            self._seen_set = s
        return s

    def add_incdir(self, d):
        d = canon_path(d)
        if d not in self.incdirs:
            self.incdirs.append(d)

    def add_dir(self, d):
        """Scan a directory recursively (no depth limit) for sources.  Symlinked
        folders are followed, each real folder once, so link loops can't hang it.
        Header folders become incdirs; folders that can't be read are reported."""
        d = canon_path(d)
        self.scanned.append(d)
        found = []
        visited = set()
        exts = tuple(e.lower() for e in self.src_ext)

        def walk_error(err):
            self.warnings.append("cannot read folder %s: %s" % (
                getattr(err, "filename", "?"), getattr(err, "strerror", None) or err))

        for root, dirs, files in os.walk(d, followlinks=True, onerror=walk_error):
            real = os.path.normcase(os.path.realpath(root))
            if real in visited:         # a link back up the tree, or a second link to it
                dirs[:] = []
                continue
            visited.add(real)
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
                if low.endswith(exts):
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

    def explain(self, path):
        """Plain-language answer to 'was this file read, and if not, why?'"""
        p = canon_path(path)
        real = os.path.normcase(os.path.realpath(p))
        if not os.path.exists(p):
            return "not found: %s" % p
        for k, f in enumerate(self.files):
            if os.path.normcase(os.path.realpath(f)) == real:
                how = "" if os.path.normcase(f) == os.path.normcase(p) else " (as %s)" % f
                return "read: source file %d of %d%s" % (k + 1, len(self.files), how)
        if real in set(os.path.normcase(os.path.realpath(f)) for f in self.libfiles):
            return "read: library file (-v)"
        rule = self.skip.rule_for(p, os.path.isdir(p))
        if rule:
            return "not read: skipped by %s" % rule
        low = p.lower()
        if low.endswith(HEADER_EXT):
            return ("not read as a source: it's a header (%s). Headers are read when a file "
                    "`includes them, and their `defines are used as a fallback" % os.path.splitext(p)[1])
        if not low.endswith(tuple(e.lower() for e in self.src_ext)):
            ext = os.path.splitext(p)[1]
            return "not read: '%s' is not a source extension (%s). Add it with +srcext+%s" % (
                ext or "(none)", " ".join(self.src_ext), ext or ".ext")
        inside = None
        for d in self.scanned:
            try:
                rel = os.path.relpath(p, d)
            except ValueError:
                continue
            if not rel.startswith(".."):
                inside = (d, rel)
                break
        if inside is None:
            return ("not read: it is not inside any folder that was scanned (%s) and not in a "
                    "filelist" % (", ".join(self.scanned) or "none"))
        d, rel = inside
        parts = rel.replace(os.sep, "/").split("/")
        cur = d
        for part in parts[:-1]:
            cur = os.path.join(cur, part)
            if part.startswith("."):
                return "not read: folder '%s' starts with a dot, and those are skipped" % cur
            r = self.skip.rule_for(cur, True)
            if r:
                return "not read: folder %s is skipped by %s" % (cur, r)
            if not os.access(cur, os.R_OK | os.X_OK):
                return "not read: folder %s can't be opened (permissions)" % cur
        return "not read, and no rule explains it; please report this"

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


class _Arg(str):
    """A filelist token that remembers where it came from (file, line)."""
    where = None


def _tokens_of_filelist(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    # /* ... */ comments, but not the '/*' inside a path glob like rtl/*.sv;
    # newlines are kept so line numbers stay right
    text = re.sub(r"(^|(?<=\s))/\*[\s\S]*?\*/",
                  lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)
    out = []
    for no, line in enumerate(text.splitlines(), 1):
        line = re.sub(r"(^|\s)(//|#).*$", "", line)
        for t in line.split():
            if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
                t = t[1:-1]            # "quoted/path.sv"
            a = _Arg(t)
            a.where = (os.path.normpath(os.path.abspath(path)), no)
            out.append(a)
    return out


def _not_found(kind, a, base):
    """'file not found' with the places that were tried and where the path came from."""
    raw = str(a)
    path = expand_env(raw)
    tried = []
    if os.path.isabs(path):
        tried.append(path)
    else:
        tried.append(os.path.normpath(os.path.join(base, path)))
        cwd_cand = os.path.normpath(os.path.abspath(path))
        if cwd_cand not in tried:
            tried.append(cwd_cand)
    msg = "%s not found: %s" % (kind, raw)
    if path != raw:
        msg += " (= %s)" % path
    left = re.findall(r"\$\{?(\w+)\}?|\$\((\w+)\)", path)
    if left:
        names = sorted(set(x or y for x, y in left))
        msg += "; environment variable %s not set" % ", ".join("$" + n for n in names)
    where = getattr(a, "where", None)
    if where:
        msg += "; from %s line %d" % (where[0], where[1])
        msg += "; looked next to the filelist: %s" % tried[0]
        if len(tried) > 1:
            msg += ", and from the folder you ran in: %s" % tried[1]
    else:
        msg += "; looked for: %s" % " and ".join(tried)
    return msg


def parse_args(args, base=None, src=None, depth=0):
    """Fill a SourceSet from command-line style args (files, dirs, options)."""
    if src is None:
        src = SourceSet()
    if base is None:
        base = os.getcwd()
    if depth == 0:
        src.skip.load(os.path.join(os.getcwd(), SKIP_FILE))
        # +srcext+ affects folder scans, so apply it before any folder is scanned
        for a in args:
            if a.startswith("+srcext+"):
                for e in a[len("+srcext+"):].split("+"):
                    if e:
                        e = e if e.startswith(".") else "." + e
                        if e.lower() not in [x.lower() for x in src.src_ext]:
                            src.src_ext.append(e)
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        nxt = args[i + 1] if i + 1 < n else None
        if a in ("-f", "-F", "-file") and nxt:
            fl = _resolve(nxt, base)
            i += 2
            if depth > 20 or not os.path.isfile(fl):
                src.warnings.append(_not_found("filelist", nxt, base))
                continue
            fl = canon_path(fl)
            src.filelists.append(fl)
            src.skip.load(os.path.join(os.path.dirname(fl), SKIP_FILE))
            parse_args(_tokens_of_filelist(fl), os.path.dirname(fl), src, depth + 1)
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
        if a.startswith("+srcext+"):
            for e in a[len("+srcext+"):].split("+"):
                if e:
                    e = e if e.startswith(".") else "." + e
                    if e.lower() not in [x.lower() for x in src.src_ext]:
                        src.src_ext.append(e)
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
            src.libdirs.append(canon_path(_resolve(nxt, base)))
            i += 2
            continue
        if a == "-v" and nxt:
            src.libfiles.append(canon_path(_resolve(nxt, base)))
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
                p = canon_path(p)
                src.filelists.append(p)
                src.skip.load(os.path.join(os.path.dirname(p), SKIP_FILE))
                parse_args(_tokens_of_filelist(p), os.path.dirname(p), src, depth + 1)
            else:
                src.add_file(p)
        else:
            src.warnings.append(_not_found("file", a, base))
        i += 1
    if depth == 0:
        src.apply_skip()
    return src
