"""GUI-independent helpers: pins of units and instances, net names."""

import os
import re

from .parser import KEYWORDS

_ID = re.compile(r"(?<![\w$'.])([A-Za-z_][A-Za-z0-9_$]*)")
_NUMLIT = re.compile(r"\d*'[sS]?[bBoOdDhH][0-9a-fA-FxXzZ?_]+")

# pin names/directions of built-in gate primitives
def gate_pins(gate, nconn):
    if gate in ("and", "nand", "or", "nor", "xor", "xnor"):
        return [("y", "output")] + [("i%d" % k, "input") for k in range(nconn - 1)]
    if gate in ("buf", "not"):
        return [("y%d" % k, "output") for k in range(nconn - 1)] + [("a", "input")]
    if gate in ("bufif0", "bufif1", "notif0", "notif1"):
        return [("y", "output"), ("a", "input"), ("en", "input")]
    if gate in ("nmos", "pmos", "rnmos", "rpmos"):
        return [("d", "output"), ("s", "input"), ("g", "input")]
    if gate in ("cmos", "rcmos"):
        return [("d", "output"), ("s", "input"), ("ng", "input"), ("pg", "input")]
    if gate in ("pullup", "pulldown"):
        return [("y%d" % k, "output") for k in range(nconn)]
    return [("t%d" % k, "inout") for k in range(nconn)]


def short_path(path):
    """Path relative to the launch folder when the file is under it, else as given."""
    try:
        rel = os.path.relpath(path)
    except ValueError:  # other drive on Windows
        return path.replace("\\", "/")
    if rel.startswith(".."):
        return path.replace("\\", "/")
    return rel.replace("\\", "/")


def nets_of(expr):
    """Base identifiers referenced by a connection expression."""
    if not expr:
        return frozenset()
    out = set()
    if "\\" in expr:  # escaped identifiers: \bus[3] (ends at whitespace)
        for m in re.finditer(r"\\\S+", expr):
            out.add(m.group(0))
        expr = re.sub(r"\\\S+", " ", expr)
    e = _NUMLIT.sub(" ", expr)
    e = re.sub(r'"[^"]*"', " ", e)
    prev = None
    while prev != e:  # drop bit/part selects: a[W-1:0] -> a
        prev = e
        e = re.sub(r"\[[^\[\]]*\]", " ", e)
    for m in _ID.finditer(e):
        w = m.group(1)
        if w not in KEYWORDS:
            out.add(w)
    return frozenset(out)


class Pin(object):
    __slots__ = ("name", "direction", "type_text", "width", "expr", "nets", "cond",
                 "is_interface", "port", "clock")

    def __init__(self, name, direction, type_text="", width=None, expr=None, cond="",
                 is_interface=False, port=None):
        self.name = name
        self.direction = direction or "?"
        self.type_text = type_text
        self.width = width
        self.expr = expr
        self.nets = nets_of(expr) if expr is not None else frozenset()
        self.cond = cond
        self.is_interface = is_interface
        self.port = port
        self.clock = False

    def width_label(self):
        if self.is_interface:
            return ""
        if self.width is not None:
            return "" if self.width == 1 else str(self.width)
        if self.port is not None and self.port.packed:
            return "".join(self.port.packed)
        return "" if self.port is None else "?"

    def side(self):
        if self.is_interface:
            return "top"
        if self.direction == "output":
            return "right"
        if self.direction == "inout":
            return "bottom"
        return "left"


def unit_pins(design, unit, env=None):
    if env is None:
        env = design.param_env(unit)
    pins = []
    for p in unit.ports:
        w = design.port_width(unit, p, env)
        d = p.direction or ("interface" if p.is_interface else None)
        pin = Pin(p.name, d, p.type_text(), w, None, p.cond, p.is_interface, p)
        pin.nets = frozenset((p.name,))
        pins.append(pin)
    return pins


def instance_pins(design, inst, parent_env=None):
    """Return (child_unit or None, kind, [Pin]) for an instance."""
    kind = design.inst_kind(inst)
    child = design.units.get(inst.type_name)
    conns = inst.conns
    if kind == "gate":
        names = gate_pins(inst.type_name, len(conns))
        pins = []
        for i, (n, e) in enumerate(conns):
            pn, d = names[i] if i < len(names) else ("t%d" % i, "inout")
            pins.append(Pin(pn, d, "", 1, e))
        return None, kind, pins
    if child is None:
        pins = []
        for i, (n, e) in enumerate(conns):
            pins.append(Pin(n if n and n != "*" else "p%d" % i, "?", "", None, e))
        return None, kind, pins
    env = design.param_env(child, inst.params, parent_env)
    named = {}
    positional = []
    star = False
    for n, e in conns:
        if n is None:
            positional.append(e)
        elif n == "*":
            star = True
        else:
            named[n] = e
    pins = []
    for i, p in enumerate(child.ports):
        if positional:
            expr = positional[i] if i < len(positional) else None
        elif p.name in named:
            expr = named[p.name]
        elif star:
            expr = p.name
        else:
            expr = None
        w = design.port_width(child, p, env)
        d = p.direction or ("interface" if p.is_interface else None)
        pins.append(Pin(p.name, d, p.type_text(), w, expr, p.cond, p.is_interface, p))
    # connections to ports the module does not have (e.g. removed by `ifdef)
    have = set(p.name for p in child.ports)
    for n, e in named.items():
        if n not in have:
            pin = Pin(n, "?", "missing port", None, e)
            pins.append(pin)
    return child, kind, pins


def group_instances(instances):
    """For very large modules: group instances by type -> [(type, [inst...])]"""
    groups = {}
    order = []
    for inst in instances:
        g = groups.get(inst.type_name)
        if g is None:
            g = groups[inst.type_name] = []
            order.append(inst.type_name)
        g.append(inst)
    return [(t, groups[t]) for t in order]
