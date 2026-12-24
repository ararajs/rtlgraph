"""Design database: parses a set of files, links units, answers queries."""

import hashlib
import os
import pickle
import re
import time
import traceback

from . import __version__
from .expr import Env, dim_size, evaluate, typed
from .filelist import SourceSet
from .lexer import lex, lex_file
from .parser import CONFIG_ONLY, GATES, KEYWORDS, parse_tokens
from .preproc import Macro, NOT_FORCED, Preprocessor, macro_key
from .view import short_path

BUILTIN_WIDTH = {
    "logic": 1, "reg": 1, "bit": 1, "wire": 1, "tri": 1, "wand": 1, "wor": 1, "uwire": 1,
    "tri0": 1, "tri1": 1, "supply0": 1, "supply1": 1, "triand": 1, "trior": 1,
    "trireg": 1, "byte": 8, "shortint": 16, "int": 32, "longint": 64, "integer": 32,
    "time": 64, "real": 64, "realtime": 64, "shortreal": 32, "": 1,
}

_TYPE_WORDS = frozenset(("signed", "unsigned", "var", "const", "packed"))


def split_type_dims(text):
    """'logic [3:0][1:0]' -> ('logic', ['[3:0]', '[1:0]'])"""
    core = []
    dims = []
    depth = 0
    cur = ""
    for c in text:
        if c == "[":
            if depth == 0:
                cur = ""
            depth += 1
        if depth:
            cur += c
        else:
            core.append(c)
        if c == "]":
            depth -= 1
            if depth == 0:
                dims.append(cur)
    return "".join(core).strip(), dims


_COMMENTS = re.compile(r'"(?:\\.|[^"\\\n])*"|/\*[\s\S]*?\*/|//[^\n]*'
                       r'|`define(?:[^\n\\]|\\\r?\n|\\.)*')   # macro bodies too
# statement start: <type> [#(...)] <name> [dims] (
_INST_LIKE = re.compile(
    r"(?:^|;)[ \t]*(?:\(\*[^*]*\*\)\s*)?"
    r"(?P<type>\\\S+|`?[A-Za-z_][\w$]*(?:::[A-Za-z_][\w$]*)?)"
    r"(?:\s*#\s*(?:\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)|[\w`$.']+)\s*|\s+)"
    r"(?P<name>\\\S+(?=\s)|[A-Za-z_][\w$]*)\s*(?:\[[^\]]*\]\s*)*\(", re.M)


def _blank_comments(text):
    """Comments, strings and `define bodies -> spaces (newlines kept, so line
    numbers stay)."""
    return _COMMENTS.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


_PROC = frozenset(("always", "always_ff", "always_comb", "always_latch", "initial", "final"))
_SPAN_BLOCKS = {"function": "endfunction", "task": "endtask", "class": "endclass",
                "covergroup": "endgroup", "property": "endproperty", "sequence": "endsequence",
                "clocking": "endclocking", "checker": "endchecker", "specify": "endspecify",
                "module": "endmodule", "macromodule": "endmodule", "interface": "endinterface",
                "program": "endprogram", "config": "endconfig"}


_SPAN_HINT = re.compile(r"\b(?:always\w*|initial|final|bind|" + "|".join(
    k for k in ("function", "task", "class", "covergroup", "property", "sequence", "clocking",
                "checker", "specify", "module", "macromodule", "interface", "program",
                "config")) + r")\b")


def _not_module_level(text, first_line):
    """Line numbers inside code where an instance can't be: procedural blocks,
    functions/tasks/classes/covergroups..., nested design units and bind statements.
    The unit's own header keyword (the first token) is not counted."""
    hits = _SPAN_HINT.findall(text)
    if len(hits) <= 1:            # only the unit's own keyword (netlists): nothing to do
        return set()
    toks = lex(text, first_line)
    n = len(toks)
    blocked = set()

    def to_semi(k):
        depth = 0
        while k < n:
            s = toks[k][1]
            if s in ("(", "[", "{", "'{"):
                depth += 1
            elif s in (")", "]", "}"):
                depth -= 1
            elif s == ";" and depth <= 0:
                return k
            k += 1
        return n - 1

    def to_end(k, kw, endkw):
        depth = 0
        while k < n:
            s = toks[k][1]
            if toks[k][0] == "id":
                if s == kw:
                    depth += 1
                elif s == endkw:
                    depth -= 1
                    if depth == 0:
                        return k
            k += 1
        return n - 1

    k = 1   # token 0 is the unit's own 'module'/'interface' keyword
    while k < n:
        kind, s, line = toks[k][0], toks[k][1], toks[k][2]
        end = None
        if kind == "id" and s in _PROC:
            j = k + 1
            if j < n and toks[j][1] == "@":
                j += 1
                if j < n and toks[j][1] == "(":
                    depth = 0
                    while j < n:
                        if toks[j][1] == "(":
                            depth += 1
                        elif toks[j][1] == ")":
                            depth -= 1
                            if depth == 0:
                                break
                        j += 1
                j += 1
            end = to_end(j, "begin", "end") if j < n and toks[j][1] == "begin" else to_semi(j)
        elif kind == "id" and s == "bind":
            end = to_semi(k)
        elif kind == "id" and s in _SPAN_BLOCKS:
            prev = toks[k - 1][1] if k else ""
            if prev in ("extern", "pure", "virtual", "import", "export", "typedef", "default",
                        "global", "assert", "assume", "cover", "restrict", "expect") \
                    or (s == "interface" and k + 1 < n and toks[k + 1][1] == "class"):
                end = to_semi(k)        # a prototype / declaration, no body
            else:
                end = to_end(k, s, _SPAN_BLOCKS[s])
        if end is not None:
            blocked.update(range(line, toks[end][2] + 1))
            k = end + 1
            continue
        k += 1
    return blocked


def _late_key(late):
    return dict((k, (m.params, m.body, m.file)) for k, m in late.items())


def _content(u):
    return len(u.instances) + len(getattr(u, "logic", ())) + len(u.typedefs)


def _macro_text(m):
    v = m.body.replace("\n", " ").strip()
    if m.params is not None:
        v = "(%s) %s" % (",".join(p[0] for p in m.params), v)
    if not v:
        return "empty"
    return v if len(v) <= 24 else v[:22] + ".."


def _describe(u):
    n = len(u.instances)
    if _content(u) == 0:
        return "empty"
    return "%d instance%s" % (n, "" if n == 1 else "s")


class FileEntry(object):
    __slots__ = ("path", "mtime", "size", "deps", "effects", "includes", "units",
                 "unit_typedefs", "warnings", "tested", "defined", "guards", "seconds",
                 "early", "skipped")


# A parse cached by one rtlgraph version is never reused by another: any change to
# the lexer, preprocessor or parser can change what a file parses to.
CACHE_VERSION = (6, __version__)


def clear_disk_cache(cache_dir=None):
    """Delete rtlgraph's cached parses; returns how many files were removed."""
    d = cache_dir or default_cache_dir()
    n = 0
    if os.path.isdir(d):
        for f in os.listdir(d):
            if f.startswith("parse_") and (f.endswith(".pickle") or ".pickle.tmp" in f):
                try:
                    os.remove(os.path.join(d, f))
                    n += 1
                except OSError:
                    pass
    return n


def default_cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "rtlgraph")


class Design(object):
    def __init__(self, src=None, cache_dir=None):
        self.src = src or SourceSet()
        self.cache_dir = cache_dir   # None: no disk cache
        self.forced = {}          # name -> value text (forced define) or None (forced undef)
        self.cache = {}           # path -> FileEntry
        self.include_cache = {}
        self.final_macros = {}
        self.units = {}           # name -> Unit (module/interface/program/udp/checker)
        self.packages = {}
        self.unit_typedefs = []
        self.files = []           # parsed file order
        self.warnings = []
        self.parents = {}         # unit name -> set of parent unit names
        self.duplicates = {}
        self.undefined = {}       # module name -> [(parent, instance)] with no definition
        self.late = {}            # macro name -> Macro defined somewhere in the design
        self._pkg_envs = {}       # package name -> its constants, worked out when needed
        self.stats = {}

    # -- disk cache ---------------------------------------------------------------
    def _cache_path(self):
        if not self.cache_dir:
            return None
        h = hashlib.sha1()
        for f in self.src.files + self.src.libfiles + self.src.incdirs + self.src.libdirs:
            h.update(f.encode("utf-8", "replace") + b"\0")
        return os.path.join(self.cache_dir, "parse_%s.pickle" % h.hexdigest()[:20])

    def load_disk_cache(self):
        p = self._cache_path()
        if not p or not os.path.isfile(p):
            return False
        try:
            with open(p, "rb") as f:
                data = pickle.load(f)
            if data.get("version") != CACHE_VERSION:
                return False
            self.cache.update(data["entries"])
            return True
        except Exception:
            return False

    def save_disk_cache(self):
        p = self._cache_path()
        if not p:
            return
        try:
            if not os.path.isdir(self.cache_dir):
                os.makedirs(self.cache_dir)
            tmp = p + ".tmp%d" % os.getpid()
            with open(tmp, "wb") as f:
                pickle.dump({"version": CACHE_VERSION, "entries": self.cache}, f,
                            protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp, p)
        except Exception:
            pass

    # -- building ---------------------------------------------------------------
    def initial_macros(self):
        m = {}
        for k, v in self.src.defines.items():
            m[k] = Macro(None, v, "<command line>", 0)
        for k, v in self.forced.items():
            if v is None:
                m.pop(k, None)
            else:
                m[k] = Macro(None, v, "<forced>", 0)
        return m

    def _entry_valid(self, e, st, macros):
        if e.mtime != st.st_mtime or e.size != st.st_size:
            return False
        for p, (mt, sz) in e.includes.items():
            try:
                s2 = os.stat(p)
            except OSError:
                return False
            if s2.st_mtime != mt or s2.st_size != sz:
                return False
        forced = self.forced
        for name, val in e.deps.items():
            if name.startswith("!"):
                if forced.get(name[1:], NOT_FORCED) != val:
                    return False
            elif name.startswith("~"):
                if macro_key(self.late.get(name[1:])) != val:
                    return False
            elif macro_key(macros.get(name)) != val:
                return False
        return True

    def _parse_one(self, path, macros):
        try:
            st = os.stat(path)
        except OSError:
            self._open_errors.append((path, 0, "cannot open file"))
            return None, False
        e = self.cache.get(path)
        if e is not None and self._entry_valid(e, st, macros):
            for name, m in e.effects.items():
                if m is None:
                    macros.pop(name, None)
                else:
                    macros[name] = m
            return e, True
        t0 = time.time()
        e = FileEntry()
        e.path = path
        e.mtime = st.st_mtime
        e.size = st.st_size
        pp = Preprocessor(macros, self.forced, self.src.incdirs, self.include_cache, self.late)
        try:
            info = {}
            toks = lex_file(path, info)
            if info["directives"]:
                res = pp.run(path, toks)
            else:
                res = pp.passthrough(path, toks)
            del toks
            units, utd, pw = parse_tokens(res.tokens, res.ctxs)
            e.warnings = list(res.warnings) + list(pw)
        except Exception as ex:  # keep going on parser bugs
            units, utd = [], []
            res = pp.res
            e.warnings = [(path, 0, "parser error: %s" % ex)]
            traceback.print_exc()
        e.deps = res.deps
        e.effects = res.effects
        e.includes = res.includes
        e.tested = res.tested
        e.defined = res.defined
        e.guards = res.guards
        e.early = res.early
        e.skipped = res.skipped
        e.units = units
        e.unit_typedefs = utd
        e.seconds = time.time() - t0
        self.cache[path] = e
        return e, False

    def build(self, progress=None):
        """Parse everything and link, independent of file order.

        Pass 1 reads the files in the given order.  Every `define seen anywhere is
        then collected, and files that used or tested a macro before its `define was
        read are parsed again with that definition (later passes re-use the cache for
        every other file).  Module, interface, package and type references are only
        resolved once all files are in, so their order never mattered.  Whatever is
        still missing at the end is reported in ``warnings`` / ``undefined``."""
        t0 = time.time()
        if not self.cache and self.cache_dir:
            if progress is not None:
                progress(0, 1, "loading cache")
            self.load_disk_cache()
        reused_total = 0
        passes = 0
        for passes in range(1, 4):
            entries, reused, files = self._one_pass(progress)
            reused_total = reused
            new_late = self._collect_late(entries)
            if _late_key(new_late) == _late_key(self.late):
                break
            self.late = new_late
        self.entries = entries
        self._src_cache = {}            # source text for check_instances, re-read per build
        self.warnings = [(None, 0, w) for w in self.src.warnings] + self._open_errors
        self.link()
        live = set(files)
        for p in list(self.cache):
            if p not in live:
                del self.cache[p]
        if reused_total < len(entries) or passes > 1:
            self.save_disk_cache()
        self.stats = {"files": len(entries), "reused": reused_total, "passes": passes,
                      "seconds": time.time() - t0, "units": len(self.units),
                      "packages": len(self.packages), "undefined": len(self.undefined)}
        if progress is not None:
            progress(len(files), len(files), "")
        return self.stats

    def _one_pass(self, progress):
        self._open_errors = []
        macros = self.initial_macros()
        files = list(self.src.files) + [f for f in self.src.libfiles if f not in self.src.files]
        self.files = []
        reused = 0
        total = len(files)
        entries = []
        idx = 0
        while idx < len(files):
            path = files[idx]
            if progress is not None:
                progress(idx, total, path)
            e, hit = self._parse_one(path, macros)
            idx += 1
            if e is None:
                continue
            reused += hit
            entries.append(e)
            self.files.append(path)
            if idx == len(files) and self.src.libdirs:
                extra = self._library_lookup(entries, set(files))
                files.extend(extra)
                total = len(files)
        self.final_macros = macros
        return entries, reused, files

    def _collect_late(self, entries):
        """First definition of every macro, wherever it is: the parsed files (and the
        headers they include) plus headers found by a folder scan that nothing
        includes."""
        late = {}
        self.late_conflicts = {}

        def add(name, m):
            if name in self.forced:
                return
            old = late.get(name)
            if old is None:
                late[name] = m
            elif (old.params, old.body) != (m.params, m.body):
                self.late_conflicts.setdefault(name, [old]).append(m)

        included = set()
        for e in entries:
            included.update(e.includes)
            for name, locs in e.defined.items():
                for (f, line, body, params) in locs:
                    add(name, Macro(params, body, f, line))
        self.lonely_headers = []
        for h in getattr(self.src, "headers", []):
            if h in included:
                continue
            try:
                toks = self._header_tokens(h)
            except OSError:
                continue
            found = False
            for t in toks:
                if t[0] == "define":
                    name, params, body = t[1]
                    add(name, Macro(params, body, h, t[2]))
                    found = True
            if found:
                self.lonely_headers.append(h)
        return late

    def _header_tokens(self, path):
        st = os.stat(path)
        ent = self.include_cache.get(path)
        if ent is not None and ent[0] == st.st_mtime and ent[1] == st.st_size:
            return ent[2]
        toks = lex_file(path)
        self.include_cache[path] = (st.st_mtime, st.st_size, toks)
        return toks

    def _library_lookup(self, entries, known):
        defined = set()
        wanted = set()
        for e in entries:
            for u in e.units:
                defined.add(u.name)
        for e in entries:
            for u in e.units:
                for inst in u.instances:
                    if inst.type_name not in defined and inst.type_name not in GATES:
                        wanted.add(inst.type_name)
        extra = []
        for name in sorted(wanted):
            for d in self.src.libdirs:
                for ext in self.src.libext:
                    p = os.path.normpath(os.path.join(d, name + ext))
                    if p not in known and os.path.isfile(p) and not self.src.skip.matches(p):
                        extra.append(p)
                        known.add(p)
                        break
                else:
                    continue
                break
        return extra

    # -- linking ---------------------------------------------------------------
    def link(self):
        self._pkg_envs = {}
        self.units = {}
        self.packages = {}
        self.unit_typedefs = []
        self.duplicates = {}
        self.skipped_units = []
        W = self.warnings
        for e in self.entries:
            W.extend(e.warnings)
            self.unit_typedefs.extend(e.unit_typedefs)
            for u in e.units:
                store = self.packages if u.kind == "package" else self.units
                if self.src.skip.module_skipped(u.name):
                    self.skipped_units.append(u)
                    continue
                old = store.get(u.name)
                if old is None:
                    store[u.name] = u
                    continue
                # Same name twice.  An empty shell (stub / black box) loses to a real
                # definition whatever the file order; otherwise the first one stays.
                if _content(old) == 0 and _content(u) > 0:
                    store[u.name] = u
                    self.duplicates.setdefault(u.name, []).append(old)
                else:
                    self.duplicates.setdefault(u.name, []).append(u)
        for name, others in self.duplicates.items():
            used = self.units.get(name) or self.packages.get(name)
            W.append((used.file, used.line, "%s %s is defined %d times: using %s:%d (%s); also in %s. "
                      "To pick another copy, add the file(s) you don't want to .rtlgraphignore" % (
                          used.kind, name, len(others) + 1, short_path(used.file), used.line, _describe(used),
                          "; ".join("%s:%d (%s)" % (short_path(o.file), o.line, _describe(o))
                                    for o in others))))

        # macros used or tested before their `define (taken from a later file)
        seen = set()
        for e in self.entries:
            for (name, how, f, line, df, dl) in e.early:
                key = (name, f, how)
                if key in seen:
                    continue
                seen.add(key)
                what = "used" if how == "use" else "tested by `ifdef"
                W.append((f, line, "`%s %s before its `define; took the one in %s:%d" % (
                    name, what, short_path(df), dl)))
        borrowed = set(n for e in self.entries for (n, _h, _f, _l, _df, _dl) in e.early)
        for name, defs in sorted(getattr(self, "late_conflicts", {}).items()):
            where = "; ".join("%s:%d (%s)" % (short_path(m.file), m.line, _macro_text(m)) for m in defs)
            msg = "`%s is defined %d times with different values: %s" % (name, len(defs), where)
            if name in borrowed:
                msg += ". Files that used it before any `define took the first one"
            W.append((defs[0].file, defs[0].line, msg))

        interfaces = set(n for n, u in self.units.items() if u.kind == "interface")
        self.parents = {}
        self.undefined = {}
        for u in self.units.values():
            for p in u.ports:
                if p.dtype in interfaces and not p.is_interface:
                    p.is_interface = True
                    p.direction = None
                elif p.direction is None and not p.is_interface and p.dtype \
                        and self.lookup_typedef(p.dtype, u) is None and not p.packed:
                    # untyped/unknown: most likely an interface defined elsewhere
                    p.is_interface = True
                if p.is_interface and p.dtype not in ("interface", "") and p.dtype not in interfaces:
                    W.append((p.file or u.file, p.line or u.line,
                              "port %s of %s: interface or type %s is not defined" % (p.name, u.name, p.dtype)))
            for pkg in u.imports:
                if pkg not in self.packages:
                    W.append((u.file, u.line, "package %s (imported by %s) is not defined" % (pkg, u.name)))
            for inst in u.instances:
                self.parents.setdefault(inst.type_name, set()).add(u.name)
                if not inst.is_gate and inst.type_name not in GATES and inst.type_name not in self.units \
                        and not self.src.skip.module_skipped(inst.type_name):
                    self.undefined.setdefault(inst.type_name, []).append((u.name, inst))
        for name, uses in sorted(self.undefined.items()):
            parent, inst = uses[0]
            more = "" if len(uses) == 1 else " and %d more place(s)" % (len(uses) - 1)
            W.append((inst.file, inst.line, "no definition for module %s (instance %s in %s%s)" % (
                name, inst.name, parent, more)))
        if self.src.skipped or self.skipped_units:
            names = [short_path(f) + ("/" if os.path.isdir(f) else "") for f in self.src.skipped] + ["module " + u.name for u in self.skipped_units]
            W.append((None, 0, "not read because of %s: %s" % (
                ", ".join(short_path(f) for f in self.src.skip.files) or "the skip list",
                ", ".join(names[:12]) + (" and %d more" % (len(names) - 12) if len(names) > 12 else ""))))
        for h in getattr(self, "lonely_headers", []):
            W.append((h, 0, "header is not `included by any file; its `defines are only used "
                            "where a macro would otherwise be undefined"))

    def check_instances(self, u):
        """Lines in u's source that look like instances but were not read.
        Returns [(line, type, name, reason)].  A second, independent look at the
        text, to catch parser gaps and code that is switched off."""
        if u.kind not in ("module", "program", "interface") or not u.file:
            return []
        cache = self.__dict__.setdefault("_src_cache", {})
        ent = cache.get(u.file)
        if ent is None:
            try:
                with open(u.file, "r", encoding="utf-8", errors="replace") as f:
                    raw = f.read()
                ent = (_blank_comments(raw).split("\n"), raw.split("\n"))
            except OSError:
                ent = ([], [])
            cache[u.file] = ent
        lines, raw_lines = ent
        if not lines or u.end_line < u.line:
            return []
        first = u.line
        body = "\n".join(lines[first - 1:u.end_line])
        blocked = _not_module_level(body, first)
        have = set(i.name for i in u.instances)
        skipped = [(a, b, c) for e in self.entries for (f, a, b, c) in e.skipped if f == u.file]
        found = []
        for m in _INST_LIKE.finditer(body):
            typ, name = m.group("type"), m.group("name")
            if name in have or typ in KEYWORDS and typ not in CONFIG_ONLY or name in KEYWORDS \
                    and name not in CONFIG_ONLY or typ in ("module", "macromodule", "interface",
                                                             "program", "bind"):
                continue
            line = first + body.count("\n", 0, m.start("name"))
            if line == u.line or line in blocked:
                continue                      # the header, or code where instances can't be
            reason = ""
            for (a, b, c) in skipped:
                if a <= line <= b:
                    reason = "switched off: needs `%s" % (c.strip("()") or "?")
                    break
            if not reason and typ.startswith("`"):
                reason = "the type comes from macro %s" % typ
            text = raw_lines[line - 1].strip() if line - 1 < len(raw_lines) else ""
            if len(text) > 90:
                text = text[:87] + "..."
            found.append((line, typ, name, reason or "not read by the parser (please report this "
                                                     "line: it may be a parser gap)", text))
        return found

    def notes_for(self, u):
        """Why a module may look different from what you expect: other definitions,
        `ifdef regions that are switched off, warnings inside it."""
        notes = []
        for o in self.duplicates.get(u.name, []):
            notes.append("another definition in %s:%d (%s) is not used" % (
                short_path(o.file), o.line, _describe(o)))
        for e in self.entries:
            for (f, a, b, cond) in e.skipped:
                if f == u.file and u.line <= a <= u.end_line:
                    notes.append("lines %d-%d are switched off: they need `%s, which is false" % (
                        a, b, cond.lstrip("(").rstrip(")") if cond else "?"))
        for (f, line, msg) in self.warnings:
            if f == u.file and u.line <= line <= u.end_line and " is defined " not in msg:
                notes.append("line %d: %s" % (line, msg))
        for (line, typ, name, reason, text) in self.check_instances(u):
            notes.append("line %d: %s %s looks like an instance but isn't shown (%s)  |  %s" % (
                line, typ, name, reason, text))
        return notes

    # -- queries ---------------------------------------------------------------
    def unit(self, name):
        return self.units.get(name) or self.packages.get(name)

    def inst_kind(self, inst):
        if inst.is_gate or inst.type_name in GATES:
            return "gate"
        u = self.units.get(inst.type_name)
        if u is None:
            return "skipped" if self.src.skip.module_skipped(inst.type_name) else "unresolved"
        return u.kind

    def tops(self):
        """Starting points for the hierarchy: modules nothing instantiates, plus a
        module for every part of the design those can't reach (a module that
        instantiates itself, modules that instantiate each other in a loop, or
        modules only used inside an interface or checker).  Why an extra one was
        added is in ``top_reasons``."""
        units = self.units
        roots = [u for u in units.values()
                 if u.kind in ("module", "program") and u.name not in self.parents]
        roots.sort(key=lambda u: (-len(u.instances), u.name))
        reach = set()

        def mark(name):
            stack = [name]
            while stack:
                n = stack.pop()
                if n in reach:
                    continue
                reach.add(n)
                u = units.get(n)
                if u is not None:
                    stack.extend(i.type_name for i in u.instances if i.type_name in units)

        for u in roots:
            mark(u.name)
        self.top_reasons = {}
        rest = [u for u in units.values()
                if u.kind in ("module", "program") and u.name not in reach]
        rest.sort(key=lambda u: (-len(u.instances), u.name))
        for u in rest:
            if u.name in reach:
                continue
            parents = sorted(self.parents.get(u.name, ()))
            kinds = dict((p, units[p].kind) for p in parents if p in units)
            if u.name in parents:
                why = "it instantiates itself"
            elif parents and all(k in ("interface", "checker") for k in kinds.values()):
                why = "only instantiated inside %s %s" % (
                    "/".join(sorted(set(kinds.values()))), ", ".join(parents))
            else:
                why = "instantiated by %s, which no top module reaches (a loop of instances)" % (
                    ", ".join(parents[:4]) + (" ..." if len(parents) > 4 else ""))
            self.top_reasons[u.name] = why
            roots.append(u)
            mark(u.name)
        return roots

    def lookup_typedef(self, dtype, unit=None):
        name = dtype.strip()
        for w in _TYPE_WORDS:
            if name.startswith(w + " "):
                name = name[len(w) + 1:]
        name = name.split()[0] if name else ""
        if not name or name in BUILTIN_WIDTH:
            return None
        if "::" in name:
            pkg, _, tn = name.rpartition("::")
            pu = self.packages.get(pkg)
            if pu is not None:
                for t in pu.typedefs:
                    if t.name == tn:
                        return t
            return None
        if unit is not None:
            for t in unit.typedefs:
                if t.name == name:
                    return t
            for pkg in unit.imports:
                pu = self.packages.get(pkg)
                if pu is not None:
                    for t in pu.typedefs:
                        if t.name == name:
                            return t
        for t in self.unit_typedefs:
            if t.name == name:
                return t
        for pu in self.packages.values():
            for t in pu.typedefs:
                if t.name == name:
                    return t
        return None

    def package_env(self, pkg_name):
        """Constants of a package: parameters, enum items, and what it imports."""
        env = self._pkg_envs.get(pkg_name)
        if env is not None:
            return env
        pu = self.packages.get(pkg_name)
        if pu is None:
            return {}
        self._pkg_envs[pkg_name] = {}        # packages that use each other end here
        env = Env(lambda name: env if name == pkg_name else self.package_env(name))
        for imp in pu.imports:
            env.update(self.package_env(imp))
        for p in pu.params:
            v = typed(evaluate(p.value, env), p.dtype)
            if v is not None:
                env[p.name] = v
        # enum items are constants too
        for t in pu.typedefs:
            if t.kind == "enum":
                nxt = 0
                for it in t.items:
                    nm, _, val = it.partition("=")
                    if val.strip():
                        vv = evaluate(val, env)
                        nxt = vv if vv is not None else nxt
                    env[nm.strip()] = nxt
                    nxt = (nxt or 0) + 1
        self._pkg_envs[pkg_name] = env
        return env

    def param_env(self, unit, overrides=None, parent_env=None):
        """Evaluate a unit's parameters; ``overrides`` are an instance's #( )."""
        env = Env(self.package_env)
        for imp in unit.imports:
            env.update(self.package_env(imp))
        over = {}
        if overrides:
            plain = [p for p in unit.params if not p.local]
            pos = 0
            for name, text in overrides:
                if name is None:
                    if pos < len(plain):
                        over[plain[pos].name] = text
                    pos += 1
                else:
                    over[name] = text
        for p in unit.params:
            text = over[p.name] if (p.name in over and not p.local) else p.value
            if p.is_type:
                # type parameters are kept as text under a private key
                env["__type__" + p.name] = text
                continue
            if p.name in over and not p.local:
                v = evaluate(text, Env(self.package_env) if parent_env is None else parent_env)
                if v is None:
                    v = evaluate(text, env)
            else:
                v = evaluate(text, env)
            v = typed(v, p.dtype)
            if v is not None:
                env[p.name] = v
        return env

    def type_width(self, dtype, packed, unit, env, depth=0):
        """Total bit width of a type, or None if unknown."""
        if depth > 16:
            return None
        base = 1
        name = dtype.strip()
        words = [w for w in name.split() if w not in _TYPE_WORDS]
        core = words[0] if words else ""
        if core in BUILTIN_WIDTH:
            base = BUILTIN_WIDTH[core]
        elif ("__type__" + core) in env:
            tcore, tdims = split_type_dims(env["__type__" + core])
            if tcore == core:
                return None
            base = self.type_width(tcore, tdims, unit, env, depth + 1)
            if base is None:
                return None
        else:
            td = self.lookup_typedef(core, unit)
            if td is None:
                return None
            base = self.typedef_width(td, depth + 1)
            if base is None:
                return None
        for d in packed:
            sz = dim_size(d, env)
            if sz is None:
                return None
            base *= int(sz)
        return base

    def typedef_env(self, td):
        if td.scope in self.packages:
            return self.package_env(td.scope), self.packages[td.scope]
        u = self.units.get(td.scope)
        if u is not None:
            return self.param_env(u), u
        return Env(self.package_env), None

    def typedef_width(self, td, depth=0):
        env, scope_unit = self.typedef_env(td)
        if td.kind in ("enum", "alias"):
            core, dims = split_type_dims(td.base)
            return self.type_width(core, dims, scope_unit, env, depth + 1)
        total = 0
        widths = []
        for (dt, packed, name, unpacked) in td.members:
            w = self.type_width(dt, packed, scope_unit, env, depth + 1)
            if w is None:
                return None
            for d in unpacked:
                sz = dim_size(d, env)
                if sz is None:
                    return None
                w *= int(sz)
            widths.append(w)
        if td.kind == "union":
            return max(widths) if widths else 0
        total = sum(widths)
        return total

    def port_width(self, unit, port, env):
        if port.is_interface:
            return None
        w = self.type_width(port.dtype, port.packed, unit, env)
        return w

    def struct_members(self, dtype, unit):
        """Members of a struct/union type as (dtype, packed, name, unpacked), else None."""
        td = self.lookup_typedef(dtype, unit)
        seen = 0
        while td is not None and td.kind == "alias" and seen < 8:
            td = self.lookup_typedef(td.base, unit)
            seen += 1
        if td is None or td.kind not in ("struct", "union"):
            return None
        return td

    def defines_table(self):
        """All macros the design tests or defines, for the Defines tab."""
        rows = {}
        guards = set()
        for e in self.entries:
            guards |= e.guards
            for name, locs in e.tested.items():
                r = rows.setdefault(name, {"name": name, "tested": [], "defined": []})
                r["tested"].extend(locs)
            for name, locs in e.defined.items():
                r = rows.setdefault(name, {"name": name, "tested": [], "defined": []})
                r["defined"].extend(locs)
        for name in list(self.src.defines) + list(self.forced):
            rows.setdefault(name, {"name": name, "tested": [], "defined": []})
        out = []
        for name, r in rows.items():
            m = self.final_macros.get(name)
            r["guard"] = name in guards
            r["state"] = "defined" if m is not None else "undefined"
            r["value"] = m.body if m is not None else ""
            r["params"] = m.params if m is not None else None
            r["forced"] = name in self.forced
            r["cmdline"] = name in self.src.defines
            out.append(r)
        out.sort(key=lambda r: (r["guard"], not r["tested"], r["name"].lower()))
        return out
