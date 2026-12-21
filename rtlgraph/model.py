"""Plain data classes for parsed design units."""


class Port(object):
    __slots__ = ("name", "direction", "dtype", "packed", "unpacked", "modport",
                 "is_interface", "default", "file", "line", "cond")

    def __init__(self, name, direction=None, dtype="", packed=None, unpacked=None,
                 modport=None, is_interface=False, default=None, file="", line=0, cond=""):
        self.name = name
        self.direction = direction      # input/output/inout/ref or None (interface / unknown)
        self.dtype = dtype              # base type text: logic, wire, my_pkg::cfg_t, axi_if ...
        self.packed = packed or []      # packed dims as text: ['[W-1:0]']
        self.unpacked = unpacked or []  # unpacked dims as text
        self.modport = modport          # for interface ports
        self.is_interface = is_interface
        self.default = default
        self.file = file
        self.line = line
        self.cond = cond                # `ifdef condition that was active

    def type_text(self):
        t = self.dtype
        if self.is_interface and self.modport:
            t = "%s.%s" % (self.dtype, self.modport)
        if self.packed:
            t = (t + " " if t else "") + "".join(self.packed)
        return t

    def decl_text(self):
        s = self.type_text()
        s = (s + " " if s else "") + self.name
        if self.unpacked:
            s += " " + "".join(self.unpacked)
        return s


class Param(object):
    __slots__ = ("name", "kind", "dtype", "value", "local", "is_type", "line", "file")

    def __init__(self, name, kind="parameter", dtype="", value="", is_type=False,
                 line=0, file=""):
        self.name = name
        self.kind = kind
        self.local = kind == "localparam"
        self.dtype = dtype
        self.value = value
        self.is_type = is_type
        self.line = line
        self.file = file


class Instance(object):
    __slots__ = ("type_name", "name", "params", "conns", "array", "gen", "is_gate",
                 "file", "line", "cond")

    def __init__(self, type_name, name, params=None, conns=None, array="", gen="",
                 is_gate=False, file="", line=0, cond=""):
        self.type_name = type_name
        self.name = name
        self.params = params or []   # [(name or None, value text)]
        self.conns = conns or []     # [(port name / None for positional / '*' , expr text)]
        self.array = array
        self.gen = gen               # generate block path, e.g. "g_lane"
        self.is_gate = is_gate
        self.file = file
        self.line = line
        self.cond = cond


class Typedef(object):
    __slots__ = ("name", "kind", "packed", "members", "base", "items", "scope", "file", "line")

    def __init__(self, name, kind, packed=False, members=None, base="", items=None,
                 scope="", file="", line=0):
        self.name = name
        self.kind = kind             # struct / union / enum / alias
        self.packed = packed
        self.members = members or []  # [Port-like: (dtype, packed list, name, unpacked list)]
        self.base = base              # alias target or enum base type
        self.items = items or []      # enum items
        self.scope = scope            # package name, module name or '$unit'
        self.file = file
        self.line = line


class Logic(object):
    """Internal logic: one continuous assign or one always block.

    kind: 'pass'  assign that only copies/concatenates signals (a = b, a = {b, c[3:0]})
          'const' assign of a constant (tie)
          'assign' any other continuous assign
          'comb' / 'ff' / 'latch'  always blocks
    """
    __slots__ = ("kind", "label", "reads", "writes", "clocks", "text", "gen", "file",
                 "line", "cond", "sel")

    def __init__(self, kind, label, reads, writes, clocks=(), text="", gen="", file="",
                 line=0, cond=""):
        self.kind = kind
        self.label = label
        self.reads = tuple(reads)
        self.writes = tuple(writes)
        self.clocks = tuple(clocks)
        self.text = text
        self.gen = gen
        self.file = file
        self.line = line
        self.cond = cond
        self.sel = ()         # names used only as an index (a[i]): a pass-through with a
                              # signal index is really a mux


class Unit(object):
    """A module, interface, program, checker, package or UDP."""
    __slots__ = ("name", "kind", "file", "line", "end_line", "params", "ports",
                 "instances", "typedefs", "imports", "signals", "modports", "ansi", "cond",
                 "inst_count", "logic")

    def __init__(self, name, kind, file="", line=0, cond=""):
        self.name = name
        self.kind = kind
        self.file = file
        self.line = line
        self.end_line = line
        self.params = []
        self.ports = []
        self.instances = []
        self.typedefs = []
        self.imports = []
        self.signals = []     # interfaces only: list of Port (direction None)
        self.modports = {}    # name -> [(direction, signal)]
        self.ansi = True
        self.cond = cond
        self.inst_count = 0
        self.logic = []       # Logic: assigns and always blocks (modules only)

    def port(self, name):
        for p in self.ports:
            if p.name == name:
                return p
        return None

    def has_interface_ports(self):
        return any(p.is_interface for p in self.ports)
