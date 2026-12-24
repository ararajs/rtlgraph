"""Small, safe constant-expression evaluator for widths and parameters."""

import re

from .lexer import lex

_BASES = {"b": 2, "o": 8, "d": 10, "h": 16}
_NUM_RE = re.compile(r"(?:(\d[\d_]*)\s*)?'([sS]?)([bBoOdDhH])\s*([0-9a-fA-FxXzZ?_]+)")


def clog2(x):
    x = int(x)
    if x <= 1:
        return 0
    return (x - 1).bit_length()


def num_value(s):
    m = _NUM_RE.match(s)
    if m:
        digits = m.group(4).replace("_", "")
        if re.search(r"[xXzZ?]", digits):
            raise ValueError("x/z literal")
        return int(digits, _BASES[m.group(3).lower()])
    if s in ("'0",):
        return 0
    if s in ("'1",):
        return 1
    s2 = s.replace("_", "")
    if re.match(r"^\d+$", s2):
        return int(s2)
    if re.match(r"^[\d.]+(e[+-]?\d+)?$", s2, re.I):
        return float(s2)
    raise ValueError(s)


_PY_OPS = {
    "+": "+", "-": "-", "*": "*", "/": "//", "%": "%", "**": "**", "<<": "<<", ">>": ">>",
    "<<<": "<<", ">>>": ">>", "&": "&", "|": "|", "^": "^", "~": "~", "(": "(", ")": ")",
    "==": "==", "!=": "!=", "<": "<", ">": ">", "<=": "<=", ">=": ">=", "&&": " and ",
    "||": " or ", "!": " not ", ",": ",",
}

_FUNCS = {
    "$clog2": clog2,
    "$bits": None,
    "$signed": lambda x: x,
    "$unsigned": lambda x: x,
}


class Env(dict):
    """Names and their values, plus ``package(name)``: the constants of a package, for
    names written as pkg::NAME."""
    __slots__ = ("package",)

    def __init__(self, package=None):
        dict.__init__(self)
        self.package = package


def evaluate(text, env):
    """Evaluate an SV constant expression.  ``env`` maps names to values (an ``Env`` also
    knows about pkg::NAME).
    Returns an int (or float) or None when it can't be worked out."""
    if text is None:
        return None
    text = text.strip()
    if not text:
        return None
    try:
        toks = lex(text)
    except Exception:
        return None
    # handle a ? b : c by converting to python's  (b if a else c) with a tiny parser
    if any(t[1] == "?" for t in toks):
        return _eval_ternary(toks, env)
    parts = []
    scope = {"__builtins__": {}}
    skip = 0
    for i, (k, s, _l) in enumerate(toks):
        if skip:
            skip -= 1
            continue
        if k == "num":
            try:
                parts.append(repr(num_value(s)))
            except ValueError:
                return None
        elif k == "id":
            if s.startswith("`"):
                return None
            names = env
            if i + 2 < len(toks) and toks[i + 1][1] == "::" and toks[i + 2][0] == "id":
                package = getattr(env, "package", None)
                names = package(s) if package else {}
                s = toks[i + 2][1]
                skip = 2
            if s not in names:
                return None
            v = names[s]
            if not isinstance(v, (int, float)):
                return None
            parts.append(repr(v))
        elif k == "sys":
            f = _FUNCS.get(s)
            if f is None:
                return None
            fname = "_f_" + s[1:]
            scope[fname] = f
            parts.append(fname)
        elif k == "op":
            py = _PY_OPS.get(s)
            if py is None:
                return None
            parts.append(py)
        else:
            return None
    expr = "".join(parts)
    try:
        v = eval(expr, scope, {})
    except Exception:
        return None
    if isinstance(v, bool):
        v = int(v)
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return v


def _eval_ternary(toks, env):
    depth = 0
    q = None
    for idx, t in enumerate(toks):
        if t[1] in ("(", "[", "{"):
            depth += 1
        elif t[1] in (")", "]", "}"):
            depth -= 1
        elif t[1] == "?" and depth == 0 and q is None:
            q = idx
        elif t[1] == ":" and depth == 0 and q is not None:
            cond = evaluate(_join(toks[:q]), env)
            if cond is None:
                return None
            return evaluate(_join(toks[q + 1:idx]) if cond else _join(toks[idx + 1:]), env)
    return None


def _join(toks):
    return " ".join(t[1] for t in toks)


def split_range(dim):
    """'[a:b]' -> ('a', 'b', op) where op is ':' '+:' '-:' or None for '[N]'."""
    s = dim.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    depth = 0
    for i, c in enumerate(s):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0:
            if s.startswith("+:", i) or s.startswith("-:", i):
                return s[:i], s[i + 2:], s[i:i + 2]
            if c == ":" and not s.startswith("::", i) and (i == 0 or s[i - 1] != ":"):
                return s[:i], s[i + 1:], ":"
    return s, None, None


def dim_size(dim, env):
    a, b, op = split_range(dim)
    if op is None:
        if a.strip() in ("", "$"):
            return None
        return evaluate(a, env)
    if op in ("+:", "-:"):
        return evaluate(b, env)
    va = evaluate(a, env)
    vb = evaluate(b, env)
    if va is None or vb is None:
        return None
    return abs(int(va) - int(vb)) + 1
