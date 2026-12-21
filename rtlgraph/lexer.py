"""SystemVerilog lexer.

Tokens are plain tuples ``(kind, text, line)`` for speed. Kinds:

``id``       identifier (escaped identifiers keep their leading backslash)
``sys``      system identifier such as ``$clog2``
``num``      number literal
``str``      string literal (with quotes)
``op``       operator / punctuation
``dir``      compiler directive or macro usage, text is the name without the backtick
``define``   a whole ```define`` line, text is ``(name, params, body)``
``include``  a whole ```include`` line, text is the raw rest of the line

Comments and whitespace are dropped.  Lines that only carry tool settings
(```timescale``, ```default_nettype`` ...) are dropped too.  Encrypted
(``pragma protect``) regions are skipped.
"""

import re

_NUM = (
    r"(?:\d[\d_]*\s*)?'[sS]?[bBoOdDhH]\s*[0-9a-fA-FxXzZ?_]+"
    r"|'[01xXzZ](?![A-Za-z0-9_])"
    r"|\d[\d_]*\.\d[\d_]*(?:[eE][+-]?\d+)?(?:fs|ps|ns|us|ms|s)?"
    r"|\d[\d_]*[eE][+-]?\d+"
    r"|\d[\d_]*(?:fs|ps|ns|us|ms|s)(?![A-Za-z0-9_$])"
    r"|\d[\d_]*"
)

_OPS = (
    r"<<<=|>>>=|===|!==|==\?|!=\?|<<=|>>=|<->|->>|\|->|\|=>|<<<|>>>|::|\+\+|--|\*\*"
    r"|==|!=|<=|>=|&&|\|\||<<|>>|->|\+=|-=|\*=|/=|%=|&=|\|=|\^=|\+:|-:|'\{|##|\.\*"
    r"|~&|~\||~\^|\^~|:=|:/|@@|[^\s]"
)

_TOKEN_RE = re.compile(
    r"[ \t\r\n\f\v]*(?:"
    r"(?P<id>[A-Za-z_][A-Za-z0-9_$]*)"
    r"|(?P<lc>//[^\n]*)"
    r"|(?P<attr>\(\*(?!\s*\))[\s\S]*?\*\))"
    r"|(?P<bc>/\*[\s\S]*?(?:\*/|\Z))"
    r'|(?P<str>"(?:\\[\s\S]|[^"\\\n])*")'
    r"|(?P<dir>`[A-Za-z_][A-Za-z0-9_$]*)"
    r"|(?P<esc>\\[^\s]+)"
    r"|(?P<num>" + _NUM + r")"
    r"|(?P<sys>\$[A-Za-z0-9_$]+)"
    r"|(?P<op>" + _OPS + r")"
    r"|(?P<end>\Z))"
)

# rest of a logical line, honouring backslash-newline continuation
_REST_OF_LINE = re.compile(r"(?:[^\\\n]|\\\r?\n|\\.)*")
_PLAIN_REST = re.compile(r"[^\n]*")
# what `include takes: just the file name ("..." or <...>) or a macro holding it.
# Everything after it on the line is ordinary code: `include can sit mid-line,
# e.g.  mod #( `include "params.svh" ) u_mod (...);
_INCLUDE_ARG = re.compile(r'[ \t]*("(?:\\.|[^"\\\n])*"|<[^>\n]*>|`[A-Za-z_][A-Za-z0-9_$]*(?:\([^)\n]*\))?)')

# directives whose whole line carries nothing structural
SKIP_LINE_DIRECTIVES = frozenset((
    "timescale", "resetall", "celldefine", "endcelldefine", "default_nettype",
    "unconnected_drive", "nounconnected_drive", "line", "begin_keywords",
    "end_keywords", "delay_mode_distributed", "delay_mode_path", "delay_mode_unit",
    "delay_mode_zero", "suppress_faults", "nosuppress_faults", "enable_portfaults",
    "disable_portfaults", "default_decay_time", "default_trireg_strength",
    "accelerate", "noaccelerate", "expand_vectornets", "noexpand_vectornets",
    "remove_gatenames", "noremove_gatenames", "remove_netnames", "noremove_netnames",
    "autoexpand_vectornets", "uselib", "file",
))

_COMMENT_IN_BODY = re.compile(r'"(?:\\.|[^"\\])*"|/\*[\s\S]*?\*/|//[^\n]*')


def _strip_body_comments(body):
    def repl(m):
        s = m.group(0)
        return s if s.startswith('"') else " "
    return _COMMENT_IN_BODY.sub(repl, body)


def _parse_define(rest):
    """Split the text after `define into (name, params, body)."""
    m = re.match(r"\s*(\\\S+|[A-Za-z_][A-Za-z0-9_$]*)", rest)
    if not m:
        return None
    name = m.group(1)
    pos = m.end()
    params = None
    if pos < len(rest) and rest[pos] == "(":
        depth = 0
        i = pos
        while i < len(rest):
            c = rest[i]
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        inner = rest[pos + 1:i]
        pos = i + 1
        params = []
        for p in _split_top_commas(inner):
            p = p.strip()
            if not p:
                continue
            if "=" in p:
                pn, dv = p.split("=", 1)
                params.append((pn.strip(), dv.strip()))
            else:
                params.append((p, None))
        params = tuple(params)
    body = rest[pos:]
    body = re.sub(r"\\\r?\n", "\n", body)
    body = _strip_body_comments(body).strip()
    return name, params, body


def _split_top_commas(s):
    out, depth, cur, i, n = [], 0, [], 0, len(s)
    while i < n:
        c = s[i]
        if c == '"':
            j = i + 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            cur.append(s[i:j + 1])
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    out.append("".join(cur))
    return out


def lex(text, first_line=1, info=None):
    """Return a list of ``(kind, text, line)`` tuples for ``text``.
    If ``info`` is a dict, ``info['directives']`` tells whether any compiler
    directive was seen (files without any can skip the preprocessor)."""
    toks = []
    append = toks.append
    match = _TOKEN_RE.match
    count = text.count
    pos = 0
    n = len(text)
    line = first_line
    lpos = 0           # position up to which newlines are counted into `line`
    directives = False
    while pos < n:
        m = match(text, pos)
        if m is None:  # cannot happen (op has a catch-all) but stay safe
            pos += 1
            continue
        kind = m.lastgroup
        start = m.start(kind)
        if start > lpos:
            line += count("\n", lpos, start)
        lpos = start
        pos = m.end()
        if kind == "id":
            append(("id", text[start:pos], line))
            continue
        if kind == "op":
            append(("op", text[start:pos], line))
            continue
        if kind == "end":
            break
        s = text[start:pos]
        if kind == "lc" or kind == "bc" or kind == "attr":
            continue
        if kind == "dir":
            name = s[1:]
            if name not in SKIP_LINE_DIRECTIVES:
                directives = True
            if name == "define":
                rm = _REST_OF_LINE.match(text, pos)
                rest = rm.group(0)
                pos = rm.end()
                d = _parse_define(rest)
                if d is not None:
                    append(("define", d, line))
                continue
            if name == "include":
                directives = True
                rm = _INCLUDE_ARG.match(text, pos)
                if rm is not None:
                    pos = rm.end()
                    append(("include", rm.group(1), line))
                else:
                    append(("include", "", line))
                continue
            if name in SKIP_LINE_DIRECTIVES:
                pos = _PLAIN_REST.match(text, pos).end()
                continue
            if name == "pragma":
                rm = _PLAIN_REST.match(text, pos)
                rest = rm.group(0)
                pos = rm.end()
                if re.search(r"\bprotect\b.*\bbegin_protected\b", rest):
                    end = re.compile(r"`pragma\s+protect\s+end_protected[^\n]*").search(text, pos)
                    pos = end.end() if end else n
                continue
            if name == "protected":
                end = text.find("`endprotected", pos)
                pos = n if end < 0 else end + len("`endprotected")
                continue
            append(("dir", name, line))
            continue
        if kind == "esc":
            kind = "id"
        append((kind, s, line))
    if info is not None:
        info["directives"] = directives
    return toks


def lex_file(path, info=None):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        text = f.read()
    return lex(text, 1, info)
