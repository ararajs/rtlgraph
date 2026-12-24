"""Constant expressions for widths and parameters, worked out by SystemVerilog's rules:
its operator precedence, integer division that cuts towards zero, real division as soon
as one side is real, and rounding to the nearest integer where a real becomes one."""

import math
import re

from .lexer import lex

_BASES = {"b": 2, "o": 8, "d": 10, "h": 16}
_NUM_RE = re.compile(r"(?:(\d[\d_]*)\s*)?'([sS]?)([bBoOdDhH])\s*([0-9a-fA-FxXzZ?_]+)")
_MAX_BITS = 1 << 20          # don't work out absurdly large powers and shifts


def clog2(x):
    x = to_int(x)
    if x <= 1:
        return 0
    return (x - 1).bit_length()


def to_int(v):
    """A real becomes the nearest integer, halves away from zero."""
    if isinstance(v, float):
        r = math.trunc(v)
        if abs(v - r) >= 0.5:
            r += 1 if v > 0 else -1
        return r
    return int(v)


def typed(v, dtype):
    """Value of a parameter declared with this type: real <-> integer as needed."""
    words = dtype.split()
    if v is None or not words:
        return v
    if words[0] in ("real", "shortreal", "realtime"):
        try:
            return float(v)
        except OverflowError:
            return None
    return to_int(v)


def show(v):
    """Text of a value; reals to 12 digits, which hides noise such as 0.1 + 0.2."""
    return repr(float("%.12g" % v)) if isinstance(v, float) else str(v)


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


class Env(dict):
    """Names and their values, plus ``package(name)``: the constants of a package, for
    names written as pkg::NAME."""
    __slots__ = ("package",)

    def __init__(self, package=None):
        dict.__init__(self)
        self.package = package


def evaluate(text, env):
    """Evaluate an SV constant expression.  ``env`` maps names to values (an ``Env`` also
    knows about pkg::NAME).  Returns an int or a float, or None when it can't be worked
    out."""
    if text is None or not text.strip():
        return None
    p = _Eval(lex(text), env)
    try:
        v = p.ternary()
    except _Syntax:
        return None
    return v if p.i == len(p.toks) else None


class _Syntax(Exception):
    pass


# binary operators, loosest first
_LEVELS = (("||",), ("&&",), ("|",), ("^", "~^", "^~"), ("&",), ("==", "!=", "===", "!=="),
           ("<", "<=", ">", ">="), ("<<", ">>", "<<<", ">>>"), ("+", "-"), ("*", "/", "%"), ("**",))


class _Eval(object):
    """Recursive descent over tokens.  A part that can't be worked out is None, which
    only matters if the result depends on it: 0 && X is 0, and 1 ? 2 : X is 2."""

    def __init__(self, toks, env):
        self.toks = toks
        self.env = env
        self.i = 0
        self.depth = 0

    def op(self):
        t = self.toks[self.i] if self.i < len(self.toks) else ("", "")
        return t[1] if t[0] == "op" else ""

    def expect(self, s):
        if self.op() != s:
            raise _Syntax()
        self.i += 1

    def ternary(self):
        self.depth += 1
        if self.depth > 60:          # nested deeper than any sane expression
            raise _Syntax()
        v = self.binary(0)
        if self.op() == "?":
            self.i += 1
            a = self.ternary()
            self.expect(":")
            b = self.ternary()
            v = None if v is None else (a if v else b)
        self.depth -= 1
        return v

    def binary(self, level):
        if level == len(_LEVELS):
            return self.unary()
        x = self.binary(level + 1)
        while self.op() in _LEVELS[level]:
            op = self.op()
            self.i += 1
            x = _apply(op, x, self.binary(level + 1))
        return x

    def unary(self):
        op = self.op()
        if op not in ("-", "+", "!", "~", "|", "~|"):
            return self.atom()
        self.i += 1
        x = self.unary()
        if x is None or (op in ("~", "|", "~|") and isinstance(x, float)):
            return None
        if op == "-":
            return -x
        if op == "~":
            return -x - 1
        if op == "+":
            return x
        return int(not x) if op in ("!", "~|") else int(bool(x))

    def atom(self):
        if self.i >= len(self.toks):
            raise _Syntax()
        kind, s = self.toks[self.i][:2]
        self.i += 1
        if kind == "num":
            try:
                return num_value(s)
            except ValueError:
                return None
        if kind == "id":
            names = self.env
            while self.op() == "::":
                package = getattr(self.env, "package", None)
                names = package(s) if package else {}
                self.i += 1
                if self.i >= len(self.toks) or self.toks[self.i][0] != "id":
                    raise _Syntax()
                s = self.toks[self.i][1]
                self.i += 1
            v = names.get(s)
            return v if isinstance(v, (int, float)) else None
        if kind == "op" and s == "(":
            v = self.ternary()
            self.expect(")")
            return v
        if kind == "sys" and s in ("$clog2", "$signed", "$unsigned"):
            self.expect("(")
            v = self.ternary()
            self.expect(")")
            return clog2(v) if v is not None and s == "$clog2" else v
        raise _Syntax()


def _apply(op, x, y):
    if op == "&&":
        if x is not None and not x or y is not None and not y:
            return 0
        return None if x is None or y is None else 1
    if op == "||":
        if x or y:
            return 1
        return None if x is None or y is None else 0
    if x is None or y is None:
        return None
    if isinstance(x, float) or isinstance(y, float):
        return _apply_real(op, x, y)
    if op in ("==", "==="):
        return int(x == y)
    if op in ("!=", "!=="):
        return int(x != y)
    if op == "<":
        return int(x < y)
    if op == "<=":
        return int(x <= y)
    if op == ">":
        return int(x > y)
    if op == ">=":
        return int(x >= y)
    if op == "|":
        return x | y
    if op == "&":
        return x & y
    if op == "^":
        return x ^ y
    if op in ("~^", "^~"):
        return ~(x ^ y)
    if op == "+":
        return x + y
    if op == "-":
        return x - y
    if op == "*":
        return x * y
    if op in ("/", "%"):
        if y == 0:
            return None
        q = abs(x) // abs(y)
        q = q if (x < 0) == (y < 0) else -q
        return q if op == "/" else x - q * y
    if op == "**":
        if y < 0:                    # integer power: a fraction becomes 0
            if x == 0:
                return None
            return 0 if abs(x) != 1 else (x if y % 2 else 1)
        return x ** y if y * x.bit_length() < _MAX_BITS else None
    if y < 0:
        return None
    if op in (">>", ">>>"):
        return x >> y
    return x << y if y < _MAX_BITS else None


def _apply_real(op, x, y):
    try:
        x, y = float(x), float(y)
        if op == "+":
            v = x + y
        elif op == "-":
            v = x - y
        elif op == "*":
            v = x * y
        elif op == "/":
            v = x / y
        elif op == "**":
            v = x ** y
        elif op in ("==", "!=", "<", "<=", ">", ">="):
            return {"==": x == y, "!=": x != y, "<": x < y, "<=": x <= y, ">": x > y,
                    ">=": x >= y}[op] + 0
        else:                        # %, shifts and bitwise operators take integers only
            return None
    except (ArithmeticError, ValueError):
        return None
    return v if isinstance(v, float) and not math.isinf(v) and not math.isnan(v) else None


def split_range(dim):
    """'[a:b]' -> ('a', 'b', op) where op is ':' '+:' '-:' or None for '[N]'."""
    s = dim.strip()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    depth = 0
    choices = 0               # a ? b : c inside the range: its ':' doesn't split it
    for i, c in enumerate(s):
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0:
            if c == "?":
                choices += 1
                continue
            if s.startswith("+:", i) or s.startswith("-:", i):
                return s[:i], s[i + 2:], s[i:i + 2]
            if c == ":" and not s.startswith("::", i) and (i == 0 or s[i - 1] != ":"):
                if choices:
                    choices -= 1
                    continue
                return s[:i], s[i + 1:], ":"
    return s, None, None


def dim_size(dim, env):
    """Number of elements of a dimension such as [7:0], [N] or [i+:4]."""
    a, b, op = split_range(dim)
    if op == ":":
        va = evaluate(a, env)
        vb = evaluate(b, env)
        if va is None or vb is None:
            return None
        return abs(to_int(va) - to_int(vb)) + 1
    v = evaluate(a if op is None else b, env)      # "" and "$" have no value
    return None if v is None else to_int(v)
