"""SystemVerilog preprocessor working on lexer tokens.

Handles `define/`undef/`undefineall, `ifdef/`ifndef/`elsif/`else/`endif
(including the SV-2023 ``ifdef (A && !B)`` form), `include and macro
expansion with arguments, defaults, `` pasting and `" stringification.

Output tokens are ``(kind, text, line, ctx)``; ``ctx`` indexes
``result.ctxs`` which holds ``(file, condition_label)`` so the parser can
tell which file a token came from and under which `ifdef it was active.

While running, the preprocessor records which macros the file looked at
(``deps``) and which macros it changed (``effects``).  The project uses
that to reuse a cached parse when only unrelated defines change.
"""

import os
import re
from collections import namedtuple

from .filelist import canon_path
from .lexer import lex, lex_file

Macro = namedtuple("Macro", "params body file line")

NOT_FORCED = "<not forced>"


def macro_key(m):
    return None if m is None else (m.params, m.body)


_SUBST_RE = re.compile(
    r'(`\\`")|(`")|(``)|("(?:\\.|[^"\\])*")|(\\\S+|[A-Za-z_][A-Za-z0-9_$]*)'
)


def substitute_body(body, params, args):
    """Text-level substitution of macro arguments into the body."""
    if not params:
        mapping = {}
    else:
        mapping = {}
        for i, (pn, default) in enumerate(params):
            a = args[i] if i < len(args) else None
            if a is None or a.strip() == "":
                a = default if default is not None else (a or "")
            mapping[pn] = a.strip()

    def repl(m):
        if m.group(1):
            return '\\"'
        if m.group(2):
            return '"'
        if m.group(3):
            return ""
        if m.group(4):
            return m.group(4)
        ident = m.group(5)
        if ident in mapping:
            return mapping[ident]
        return ident

    # A backtick in front of an identifier is a nested macro call: keep it
    # by not letting the identifier be replaced when it's preceded by `.
    out = []
    pos = 0
    for m in _SUBST_RE.finditer(body):
        out.append(body[pos:m.start()])
        st = m.start()
        if (m.group(5) and st > 0 and body[st - 1] == "`"
                and not (st > 1 and body[st - 2] == "`")):
            out.append(m.group(5))
        else:
            out.append(repl(m))
        pos = m.end()
    out.append(body[pos:])
    return "".join(out)


class PreprocResult(object):
    __slots__ = ("tokens", "ctxs", "deps", "effects", "includes", "tested",
                 "defined", "guards", "warnings", "early", "skipped")

    def __init__(self):
        self.tokens = []
        self.ctxs = []
        self.deps = {}
        self.effects = {}
        self.includes = {}
        self.tested = {}
        self.defined = {}
        self.guards = set()
        self.warnings = []
        self.early = []     # (name, 'use'/'test', file, line, def file, def line): a macro
                            # used before its `define (taken from a later file)
        self.skipped = []   # (file, first line, last line, condition): code switched off


class Preprocessor(object):
    """Runs over one source file.  ``macros`` is the live macro table and is
    updated in place, so files that follow see the defines of earlier files
    (single compilation unit semantics, like most simulators)."""

    MAX_DEPTH = 64
    # Characters one macro use may expand to, nested uses included.  A macro that ends up in
    # its own arguments can double at every level, which the depth limit alone does not stop.
    # Every use counts 20 on top of its text, so that many tiny ones stop soon as well.
    MAX_TEXT = 2000000

    def __init__(self, macros, forced, incdirs, include_cache, late=None):
        self.macros = macros
        # Definitions found anywhere in the design (any file, any order).  Used when a
        # macro is used or tested before its `define has been read, so the result does
        # not depend on file order.  A file never borrows a macro it defines itself
        # (include guards, local defaults).
        self.late = late or {}
        self.own = {}
        self.forced = forced  # name -> body string (forced define) or None (forced undef)
        self.incdirs = incdirs
        self.include_cache = include_cache  # path -> (mtime, size, tokens)

    # -- helpers -----------------------------------------------------------
    def _lookup(self, name, record=True):
        r = self.res
        if record and name not in self.modified and name not in r.deps:
            r.deps[name] = macro_key(self.macros.get(name))
        return self.macros.get(name)

    def _lookup_late(self, name, record, line, how):
        m = self._lookup(name, record)
        if m is not None or not record:
            return m
        self._forced_dep(name)
        if name in self.forced:
            return None
        own = self.own.get(self.cur_file)
        if own is not None and name in own:
            return None
        key = "~" + name
        lm = self.late.get(name)
        if key not in self.res.deps:
            self.res.deps[key] = macro_key(lm)
        if lm is None or lm.file == self.cur_file:
            return None
        self.res.early.append((name, how, self.cur_file, line, lm.file, lm.line))
        return lm

    def _close_skip(self, fr, line):
        if fr[5] is not None:
            self.res.skipped.append((self.cur_file, fr[5], line, fr[3]))
            fr[5] = None

    def _open_skip(self, fr, line):
        if fr[0] and not fr[1]:
            fr[5] = line

    def _forced_dep(self, name):
        key = "!" + name
        if key not in self.res.deps:
            self.res.deps[key] = self.forced.get(name, NOT_FORCED) if name in self.forced else NOT_FORCED

    def _ctx(self):
        key = (self.cur_file, self.cond_label)
        c = self.ctx_ids.get(key)
        if c is None:
            c = len(self.res.ctxs)
            self.res.ctxs.append(key)
            self.ctx_ids[key] = c
        return c

    def _refresh_cond(self):
        labels = [f[3] for f in self.conds if f[3]]
        self.cond_label = " && ".join(labels)
        self.active = self.conds[-1][1] if self.conds else True
        self.cur_ctx = self._ctx()

    def _next(self):
        stack = self.stack
        while stack:
            fr = stack[-1]
            toks = fr[0]
            i = fr[1]
            if i < len(toks):
                fr[1] = i + 1
                t = toks[i]
                if fr[3] is not None:
                    return (t[0], t[1], fr[3])
                return t
            stack.pop()
            if fr[4]:  # file frame: restore file
                self.cur_file = stack[-1][2] if stack else self.cur_file
                self.cur_ctx = self._ctx()
        return None

    def _note_tested(self, name, line):
        lst = self.res.tested.setdefault(name, [])
        if len(lst) < 50:
            lst.append((self.cur_file, line))

    def _read_condition(self, line, record):
        """Read the operand of `ifdef/`ifndef/`elsif.  Returns (value, label)."""
        t = self._next()
        if t is None:
            return False, "?"
        if t[0] == "op" and t[1] == "(":
            # SV-2023 expression: identifiers with ! && || -> <-> and parens
            parts, labels, depth = [], [], 1
            while True:
                u = self._next()
                if u is None:
                    break
                k, s = u[0], u[1]
                if k == "op" and s == "(":
                    depth += 1
                elif k == "op" and s == ")":
                    depth -= 1
                    if depth == 0:
                        break
                labels.append(s)
                if k == "id":
                    self._note_tested(s, line)
                    parts.append("True" if self._lookup_late(s, record, line, "test") is not None
                                 else "False")
                elif s == "&&":
                    parts.append(" and ")
                elif s == "||":
                    parts.append(" or ")
                elif s == "!":
                    parts.append(" not ")
                elif s in ("(", ")"):
                    parts.append(s)
                elif s == "->":
                    parts.append(" <= ")
                elif s == "<->":
                    parts.append(" == ")
            try:
                val = bool(eval("".join(parts), {"__builtins__": {}}, {}))
            except Exception:
                val = False
            return val, "(" + " ".join(labels) + ")"
        name = t[1]
        self._note_tested(name, line)
        return self._lookup_late(name, record, line, "test") is not None, name

    def _resolve_include(self, raw, line):
        raw = raw.strip()
        m = re.match(r'"([^"]+)"|<([^>]+)>', raw)
        if not m:
            if raw.startswith("`"):
                name = re.match(r"`(\w+)", raw)
                mac = self._lookup(name.group(1)) if name else None
                if mac is not None:
                    return self._resolve_include(mac.body, line)
            self.res.warnings.append((self.cur_file, line, "cannot read `include %s" % raw))
            return None
        fname = m.group(1) or m.group(2)
        cands = []
        if m.group(1):
            cands.append(os.path.join(os.path.dirname(self.cur_file), fname))
        for d in self.incdirs:
            cands.append(os.path.join(d, fname))
        if m.group(1):
            cands.append(fname)
        for c in cands:
            if os.path.isfile(c):
                return canon_path(c)
        self.res.warnings.append((self.cur_file, line, "`include file not found: %s" % fname))
        return None

    def _lex_include(self, path):
        try:
            st = os.stat(path)
        except OSError:
            return []
        ent = self.include_cache.get(path)
        if ent is not None and ent[0] == st.st_mtime and ent[1] == st.st_size:
            toks = ent[2]
        else:
            toks = lex_file(path)
            self.include_cache[path] = (st.st_mtime, st.st_size, toks)
        self.own[path] = set(t[1][0] for t in toks if t[0] == "define")
        self.res.includes[path] = (st.st_mtime, st.st_size)
        self._detect_guard(toks)
        return toks

    def _detect_guard(self, toks):
        if (len(toks) >= 3 and toks[0][0] == "dir" and toks[0][1] == "ifndef"
                and toks[2][0] == "define" and toks[2][1][0] == toks[1][1]):
            self.res.guards.add(toks[1][1])

    def _read_macro_args(self):
        t = self._next()
        if t is None or t[0] != "op" or t[1] != "(":
            return None, t
        args, cur, depth = [], [], 1
        while True:
            u = self._next()
            if u is None:
                break
            k, s = u[0], u[1]
            if k == "op":
                if s in ("(", "[", "{", "'{"):
                    depth += 1
                elif s in (")", "]", "}"):
                    depth -= 1
                    if depth == 0:
                        break
                elif s == "," and depth == 1:
                    args.append(" ".join(cur))
                    cur = []
                    continue
            cur.append("`" + s if k == "dir" else s)
        args.append(" ".join(cur))
        return args, None

    # -- main --------------------------------------------------------------
    def passthrough(self, path, tokens):
        """For files without any directive: no preprocessing needed.  The
        3-tuples are used as is; the parser reads a missing ctx as 0."""
        self.res = res = PreprocResult()
        res.ctxs.append((path, ""))
        res.tokens = tokens
        return res

    def run(self, path, tokens=None):
        self.res = res = PreprocResult()
        self.modified = set()
        self.ctx_ids = {}
        self.conds = []  # [parent_active, active, taken, label, prev_labels]
        self.cur_file = path
        self.expanded = 0
        self.too_deep = False
        self.cond_label = ""
        self.active = True
        self.cur_ctx = self._ctx()
        if tokens is None:
            tokens = lex_file(path)
        self.own[path] = set(t[1][0] for t in tokens if t[0] == "define")
        self._detect_guard(tokens)
        # frame: [tokens, index, file, line_override, is_file_frame, depth]
        self.stack = [[tokens, 0, path, None, True, 0]]
        out = res.tokens
        append = out.append
        macros = self.macros
        forced = self.forced

        while True:
            t = self._next()
            if t is None:
                break
            kind = t[0]
            if kind == "dir":
                name = t[1]
                line = t[2]
                if name in ("ifdef", "ifndef"):
                    parent = self.active
                    val, label = self._read_condition(line, parent)
                    if name == "ifndef":
                        val = not val
                        label = "!" + label
                    act = parent and val
                    fr = [parent, act, val, label, [label], None]
                    self.conds.append(fr)
                    self._open_skip(fr, line)
                    self._refresh_cond()
                    continue
                if name == "elsif":
                    if not self.conds:
                        res.warnings.append((self.cur_file, line, "`elsif without `ifdef"))
                        continue
                    fr = self.conds[-1]
                    self._close_skip(fr, line)
                    val, label = self._read_condition(line, fr[0] and not fr[2])
                    neg = " && ".join("!" + p if not p.startswith("!") else p[1:] for p in fr[4])
                    act = fr[0] and (not fr[2]) and val
                    fr[1] = act
                    fr[2] = fr[2] or val
                    fr[3] = (neg + " && " + label) if neg else label
                    fr[4].append(label)
                    self._open_skip(fr, line)
                    self._refresh_cond()
                    continue
                if name == "else":
                    if not self.conds:
                        res.warnings.append((self.cur_file, line, "`else without `ifdef"))
                        continue
                    fr = self.conds[-1]
                    self._close_skip(fr, line)
                    fr[1] = fr[0] and not fr[2]
                    fr[2] = True
                    fr[3] = " && ".join("!" + p if not p.startswith("!") else p[1:] for p in fr[4])
                    self._open_skip(fr, line)
                    self._refresh_cond()
                    continue
                if name == "endif":
                    if self.conds:
                        self._close_skip(self.conds[-1], line)
                        self.conds.pop()
                        self._refresh_cond()
                    else:
                        res.warnings.append((self.cur_file, line, "`endif without `ifdef"))
                    continue
                if not self.active:
                    continue
                if name == "undef":
                    u = self._next()
                    if u is not None:
                        self._forced_dep(u[1])
                        if u[1] not in forced:
                            macros.pop(u[1], None)
                            self.modified.add(u[1])
                            res.effects[u[1]] = None
                    continue
                if name == "undefineall":
                    for k in list(macros.keys()):
                        if k not in forced:
                            del macros[k]
                            self.modified.add(k)
                            res.effects[k] = None
                    continue
                if name == "__FILE__":
                    append(("str", '"%s"' % self.cur_file.replace("\\", "/"), line, self.cur_ctx))
                    continue
                if name == "__LINE__":
                    append(("num", str(line), line, self.cur_ctx))
                    continue
                # macro usage
                mac = self._lookup_late(name, True, line, "use")
                if mac is None:
                    args, putback = self._read_macro_args()
                    if args is not None:
                        # `NAME(...) we know nothing about: leave the whole call out.  Kept
                        # in, it reads like an instance and swallows the next statement.
                        res.warnings.append((self.cur_file, line,
                                             "undefined macro `%s(...) left out" % name))
                        continue
                    res.warnings.append((self.cur_file, line, "undefined macro `%s" % name))
                    append(("id", "`" + name, line, self.cur_ctx))
                    if putback is not None:
                        self.stack.append([[putback], 0, self.cur_file, None, False,
                                           self.stack[-1][5] if self.stack else 0])
                    continue
                depth = self.stack[-1][5] + 1 if self.stack else 1
                if depth > self.MAX_DEPTH:
                    if not self.too_deep:   # once per macro use
                        self.too_deep = True
                        res.warnings.append((self.cur_file, line, "macro recursion too deep at `%s" % name))
                    continue
                if depth == 1:
                    self.expanded = 0
                    self.too_deep = False
                args = []
                if mac.params is not None:
                    args, putback = self._read_macro_args()
                    if args is None:
                        args = []
                        if putback is not None:
                            # not a call: put the token back
                            self.stack.append([[putback], 0, self.cur_file, None, False, depth - 1])
                text = substitute_body(mac.body, mac.params, args)
                before = self.expanded
                self.expanded += len(mac.body if mac.params is None else text) + 20
                if self.expanded > self.MAX_TEXT:
                    if before <= self.MAX_TEXT:
                        res.warnings.append((self.cur_file, line, "macro text too long at `%s, the rest is left out" % name))
                    continue
                body_toks = lex(text)
                if body_toks:
                    self.stack.append([body_toks, 0, self.cur_file, line, False, depth])
                continue

            if kind == "define":
                if not self.active:
                    continue
                name, params, body = t[1]
                line = t[2]
                lst = res.defined.setdefault(name, [])
                if len(lst) < 20:
                    lst.append((self.cur_file, line, body, params))
                self._forced_dep(name)
                if name in forced:
                    continue
                m = Macro(params, body, self.cur_file, line)
                macros[name] = m
                self.modified.add(name)
                res.effects[name] = m
                continue

            if kind == "include":
                if not self.active:
                    continue
                p = self._resolve_include(t[1], t[2])
                if p is None:
                    continue
                if len(self.stack) > self.MAX_DEPTH:
                    res.warnings.append((self.cur_file, t[2], "`include nesting too deep"))
                    continue
                toks = self._lex_include(p)
                self.stack.append([toks, 0, p, None, True, self.stack[-1][5]])
                self.cur_file = p
                self.cur_ctx = self._ctx()
                continue

            if self.active:
                append((kind, t[1], t[2], self.cur_ctx))

        if self.conds:
            res.warnings.append((path, 0, "missing `endif (%d open)" % len(self.conds)))
        return res
