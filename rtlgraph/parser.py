"""Light-weight structural SystemVerilog parser.

It does not build a full syntax tree.  It walks the preprocessed token list
and picks out what a hierarchy viewer needs: design units, their
parameters and ports, instances (modules, interfaces, gates, UDPs),
typedefs (struct / union / enum), interface signals and modports.
Everything else (always blocks, functions, assertions ...) is skipped with
bracket-aware scanning, so unknown constructs do not derail the parse.
"""

from .model import Instance, Logic, Param, Port, Typedef, Unit

DIRECTIONS = frozenset(("input", "output", "inout", "ref"))

NET_TYPES = frozenset(("wire", "tri", "wand", "wor", "triand", "trior", "tri0", "tri1",
                       "supply0", "supply1", "uwire", "trireg", "interconnect"))

DATA_TYPES = frozenset(("logic", "reg", "bit", "byte", "shortint", "int", "longint",
                        "integer", "time", "real", "shortreal", "realtime", "string",
                        "chandle", "event", "signed", "unsigned", "struct", "union",
                        "enum", "void"))

DECL_PREFIX = frozenset(("var", "const", "static", "automatic", "rand", "randc"))

GATES = frozenset(("and", "nand", "or", "nor", "xor", "xnor", "buf", "not", "bufif0",
                   "bufif1", "notif0", "notif1", "nmos", "pmos", "cmos", "rnmos", "rpmos",
                   "rcmos", "tran", "tranif0", "tranif1", "rtran", "rtranif0", "rtranif1",
                   "pullup", "pulldown"))

PROCEDURAL = frozenset(("always", "always_ff", "always_comb", "always_latch", "initial",
                        "final"))

BLOCKS = {
    "function": "endfunction", "task": "endtask", "class": "endclass",
    "covergroup": "endgroup", "property": "endproperty", "sequence": "endsequence",
    "clocking": "endclocking", "specify": "endspecify", "table": "endtable",
    "randsequence": "endsequence", "config": "endconfig", "checker": "endchecker",
    "program": "endprogram", "primitive": "endprimitive", "package": "endpackage",
    "module": "endmodule", "macromodule": "endmodule", "interface": "endinterface",
}

SKIP_TO_SEMI = frozenset(("assign", "alias", "defparam", "genvar", "timeunit",
                          "timeprecision", "let", "nettype", "export", "bind", "extern",
                          "pure", "specparam", "pulsestyle_onevent", "pulsestyle_ondetect",
                          "showcancelled", "noshowcancelled", "default", "global",
                          "virtual", "constraint", "dist"))

ASSERTIONS = frozenset(("assert", "assume", "cover", "restrict", "expect"))

UNIT_KW = {"module": "endmodule", "macromodule": "endmodule", "interface": "endinterface",
           "program": "endprogram", "checker": "endchecker"}

END_UNIT = frozenset(("endmodule", "endinterface", "endprogram", "endchecker", "endpackage",
                      "endprimitive"))

KEYWORDS = frozenset((
    "accept_on alias always always_comb always_ff always_latch and assert assign assume "
    "automatic before begin bind bins binsof bit break buf bufif0 bufif1 byte case casex "
    "casez cell chandle checker class clocking cmos config const constraint context "
    "continue cover covergroup coverpoint cross deassign default defparam design disable "
    "dist do edge else end endcase endchecker endclass endclocking endconfig endfunction "
    "endgenerate endgroup endinterface endmodule endpackage endprimitive endprogram "
    "endproperty endspecify endsequence endtable endtask enum event eventually expect "
    "export extends extern final first_match for force foreach forever fork forkjoin "
    "function generate genvar global highz0 highz1 if iff ifnone ignore_bins illegal_bins "
    "implements implies import incdir include initial inout input inside instance int "
    "integer interconnect interface intersect join join_any join_none large let liblist "
    "library local localparam logic longint macromodule matches medium modport module "
    "nand negedge nettype new nexttime nmos nor noshowcancelled not notif0 notif1 null or "
    "output package packed parameter pmos posedge primitive priority program property "
    "protected pull0 pull1 pulldown pullup pulsestyle_ondetect pulsestyle_onevent pure rand "
    "randc randcase randsequence rcmos real realtime ref reg reject_on release repeat "
    "restrict return rnmos rpmos rtran rtranif0 rtranif1 s_always s_eventually s_nexttime "
    "s_until s_until_with scalared sequence shortint shortreal showcancelled signed small "
    "soft solve specify specparam static string strong strong0 strong1 struct super "
    "supply0 supply1 sync_accept_on sync_reject_on table tagged task this throughout time "
    "timeprecision timeunit tran tranif0 tranif1 tri tri0 tri1 triand trior trireg type "
    "typedef union unique unique0 unsigned until until_with untyped use uwire var vectored "
    "virtual void wait wait_order wand weak weak0 weak1 while wildcard wire with within "
    "wor xnor xor"
).split())

# Reserved only inside config blocks; fine as module / instance names elsewhere.
CONFIG_ONLY = frozenset(("cell", "design", "instance", "library", "liblist", "use", "incdir",
                         "include"))

OPEN = {"(": ")", "[": "]", "{": "}", "'{": "}"}
CLOSE = frozenset((")", "]", "}"))


_SPACE_BEFORE_DIM = frozenset(("logic", "bit", "reg", "wire", "signed", "unsigned", "tri", "var",
                               "byte", "int", "integer", "uwire", "wand", "wor"))


def _word(c):
    return c.isalnum() or c in "_$`\\'"


def tjoin(toks):
    """Join token texts into readable source text."""
    if len(toks) == 1:
        return toks[0][1]
    out = []
    prev = ""
    for t in toks:
        s = t[1]
        if out and prev and s and _word(prev[-1]) and _word(s[0]):
            out.append(" ")
        elif s == "[" and prev in _SPACE_BEFORE_DIM:
            out.append(" ")
        elif out and s in ("=", "?", "&&", "||") or prev in ("=", "?", "&&", "||", ","):
            out.append(" ")
        out.append(s)
        prev = s
    return "".join(out)


def strip_attributes(toks):
    """Remove (* attribute *) instances; keep @(*)."""
    out = []
    i, n = 0, len(toks)
    while i < n:
        t = toks[i]
        if (t[1] == "(" and i + 2 < n and toks[i + 1][1] == "*" and toks[i + 2][1] != ")"
                and t[0] == "op" and not (out and out[-1][1] == "@")):
            j = i + 2
            while j + 1 < n and not (toks[j][1] == "*" and toks[j + 1][1] == ")"):
                j += 1
            i = j + 2
            continue
        out.append(t)
        i += 1
    return out


class Parser(object):
    def __init__(self, tokens, ctxs):
        self.toks = tokens  # (* attributes *) are already dropped by the lexer
        self.n = len(self.toks)
        self.ctxs = ctxs
        self.units = []
        self.unit_typedefs = []   # $unit scope typedefs
        self.file_imports = []    # $unit scope imports (apply to later units)
        self.loop_next = False    # a generate `for` header was just read
        self.warnings = []

    # -- token helpers ----------------------------------------------------
    def s(self, i):
        return self.toks[i][1] if i < self.n else ""

    def k(self, i):
        return self.toks[i][0] if i < self.n else "eof"

    def loc(self, i):
        if i >= self.n:
            i = self.n - 1
        if i < 0:
            return "", 0, ""
        t = self.toks[i]
        f, c = self.ctxs[t[3] if len(t) > 3 else 0]
        return f, t[2], c

    def match_group(self, i):
        """i at an opener; return index after the matching closer."""
        depth = 0
        toks = self.toks
        n = self.n
        while i < n:
            s = toks[i][1]
            if toks[i][0] == "op":
                if s in OPEN:
                    depth += 1
                elif s in CLOSE:
                    depth -= 1
                    if depth == 0:
                        return i + 1
            i += 1
        return n

    def skip_to_semi(self, i):
        """Return index after the next ';' at bracket depth 0."""
        toks = self.toks
        n = self.n
        while i < n:
            t = toks[i]
            s = t[1]
            if t[0] == "op":
                if s == ";":
                    return i + 1
                if s in OPEN:
                    i = self.match_group(i)
                    continue
            elif t[0] == "id" and s in END_UNIT:
                return i
            i += 1
        return n

    def split_commas(self, a, b):
        """Split toks[a:b] on depth-0 commas -> list of (start, end)."""
        items = []
        start = a
        i = a
        toks = self.toks
        while i < b:
            t = toks[i]
            if t[0] == "op":
                if t[1] in OPEN:
                    i = self.match_group(i)
                    continue
                if t[1] == ",":
                    items.append((start, i))
                    start = i + 1
            i += 1
        items.append((start, b))
        return items

    def skip_block(self, i, kw, endkw):
        """i at block keyword; return index after the matching end keyword."""
        depth = 0
        toks = self.toks
        n = self.n
        while i < n:
            t = toks[i]
            if t[0] == "id":
                if t[1] == kw:
                    # `wait fork`, `disable fork` etc are not blocks; `extern function` neither
                    depth += 1
                elif t[1] == endkw:
                    depth -= 1
                    if depth == 0:
                        i += 1
                        if self.s(i) == ":":
                            i += 2
                        return i
            elif t[0] == "op" and t[1] in OPEN:
                i = self.match_group(i)
                continue
            i += 1
        return n

    def skip_stmt(self, i):
        """Skip one procedural statement starting at i."""
        n = self.n
        while i < n:
            s = self.s(i)
            k = self.k(i)
            if k == "op" and s == "@":
                i += 1
                if self.s(i) == "(":
                    i = self.match_group(i)
                elif self.s(i) == "*":
                    i += 1
                else:
                    i += 1
                    while self.s(i) == ".":
                        i += 2
                continue
            if k == "op" and s in ("#", "##"):
                i += 1
                if self.s(i) == "(":
                    i = self.match_group(i)
                else:
                    i += 1
                continue
            if k == "id" and i + 1 < n and self.s(i + 1) == ":" and s not in KEYWORDS:
                i += 2
                continue
            if s in ("unique", "unique0", "priority"):
                i += 1
                continue
            break
        if i >= n:
            return n
        s = self.s(i)
        if s == ";":
            return i + 1
        if s == "begin":
            return self.skip_block(i, "begin", "end")
        if s == "fork":
            depth = 0
            while i < n:
                w = self.s(i)
                if w == "fork":
                    depth += 1
                elif w in ("join", "join_any", "join_none"):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        if self.s(i) == ":":
                            i += 2
                        return i
                elif self.k(i) == "op" and w in OPEN:
                    i = self.match_group(i)
                    continue
                i += 1
            return n
        if s == "if":
            i += 1
            if self.s(i) == "(":
                i = self.match_group(i)
            i = self.skip_stmt(i)
            if self.s(i) == "else":
                i = self.skip_stmt(i + 1)
            return i
        if s in ("case", "casex", "casez", "randcase"):
            return self.skip_block(i, s, "endcase") if s != "randcase" else self.skip_block(i, s, "endcase")
        if s in ("for", "foreach", "while", "repeat"):
            i += 1
            if self.s(i) == "(":
                i = self.match_group(i)
            return self.skip_stmt(i)
        if s == "forever":
            return self.skip_stmt(i + 1)
        if s == "do":
            i = self.skip_stmt(i + 1)
            if self.s(i) == "while":
                i = self.skip_to_semi(i)
            return i
        if s in ASSERTIONS:
            return self.skip_assertion(i)
        if s == "wait":
            i += 1
            if self.s(i) == "fork":
                return self.skip_to_semi(i)
            if self.s(i) == "(":
                i = self.match_group(i)
            return self.skip_stmt(i)
        return self.skip_to_semi(i)

    def skip_assertion(self, i):
        i += 1
        while self.s(i) in ("property", "final", "sequence"):
            i += 1
        if self.s(i) == "#":
            i += 2
        if self.s(i) == "(":
            i = self.match_group(i)
        i = self.skip_stmt(i)
        if self.s(i) == "else":
            i = self.skip_stmt(i + 1)
        return i

    # -- shared pieces ----------------------------------------------------
    def split_decl_item(self, a, b):
        """For toks[a:b] = <type tokens> name <unpacked dims> [= default]:
        return (type_start, type_end, name_index, unpacked list, default text)."""
        toks = self.toks
        default = None
        # '=' at depth 0
        i = a
        while i < b:
            t = toks[i]
            if t[0] == "op":
                if t[1] in OPEN:
                    i = self.match_group(i)
                    continue
                if t[1] == "=":
                    default = tjoin(toks[i + 1:b])
                    b = i
                    break
            i += 1
        # peel unpacked dims from the end
        unpacked = []
        e = b
        while e > a and toks[e - 1][1] == "]":
            # find matching '['
            depth = 0
            j = e - 1
            while j >= a:
                s = toks[j][1]
                if s == "]":
                    depth += 1
                elif s == "[":
                    depth -= 1
                    if depth == 0:
                        break
                j -= 1
            if j < a:
                break
            unpacked.insert(0, tjoin(toks[j:e]))
            e = j
        name_i = e - 1
        return a, name_i, name_i, unpacked, default

    def parse_type(self, a, b):
        """Parse type tokens toks[a:b] -> (base type text, packed dims list)."""
        toks = self.toks
        base = []
        packed = []
        i = a
        while i < b:
            t = toks[i]
            if t[0] == "op" and t[1] == "[":
                j = self.match_group(i)
                packed.append(tjoin(toks[i:j]))
                i = j
                continue
            if t[0] == "op" and t[1] == "{":
                j = self.match_group(i)
                base.append(("op", "{...}"))
                i = j
                continue
            if t[0] == "op" and t[1] == "#" and i + 1 < b and toks[i + 1][1] == "(":
                j = self.match_group(i + 1)
                base.extend(toks[i:j])
                i = j
                continue
            base.append(t)
            i += 1
        return tjoin(base), packed

    def parse_param_list(self, a, b, unit, in_header):
        """Parameter declarations in toks[a:b] (inside #( ) or after 'parameter')."""
        kind = "parameter"
        is_type = False
        dtype = ""
        for (x, y) in self.split_commas(a, b):
            if x >= y:
                continue
            i = x
            had_kw = False
            if self.s(i) in ("parameter", "localparam"):
                kind = self.s(i)
                i += 1
                had_kw = True
                is_type = False
                dtype = ""
            if self.s(i) == "type":
                is_type = True
                i += 1
                had_kw = True
                dtype = ""
            ts, te, ni, unpacked, default = self.split_decl_item(i, y)
            if ni < i:
                continue
            if te > ts:
                bt, packed = self.parse_type(ts, te)
                dtype = (bt + " " + "".join(packed)).strip()
            elif had_kw:
                dtype = ""
            f, line, _c = self.loc(ni)
            unit.params.append(Param(self.s(ni), kind, dtype, default or "", is_type,
                                     line, f))

    def parse_connections(self, a, b):
        """Named or positional connections inside ( ) spanning toks[a:b]."""
        conns = []
        toks = self.toks
        for (x, y) in self.split_commas(a, b):
            if x >= y:
                if len(conns) or b > a:
                    conns.append((None, ""))
                continue
            if toks[x][1] == ".*":
                conns.append(("*", ""))
                continue
            if toks[x][1] == "." and x + 1 < y:
                name = toks[x + 1][1]
                if x + 2 < y and toks[x + 2][1] == "(":
                    e = self.match_group(x + 2)
                    conns.append((name, tjoin(toks[x + 3:e - 1])))
                else:
                    conns.append((name, name))
                continue
            conns.append((None, tjoin(toks[x:y])))
        if len(conns) == 1 and conns[0] == (None, ""):
            return []
        return conns

    # -- top level ----------------------------------------------------------
    def parse(self):
        i = 0
        n = self.n
        while i < n:
            t = self.toks[i]
            s = t[1]
            if t[0] != "id":
                i += 1
                continue
            if s in UNIT_KW:
                if s == "interface" and self.s(i + 1) == "class":
                    i = self.skip_block(i + 1, "class", "endclass")
                    continue
                i = self.parse_unit(i)
            elif s == "package":
                i = self.parse_unit(i)
            elif s == "primitive":
                i = self.parse_unit(i)
            elif s == "typedef":
                i = self.parse_typedef(i, self.unit_typedefs, "$unit")
            elif s in ("class",):
                i = self.skip_block(i, "class", "endclass")
            elif s == "virtual" and self.s(i + 1) == "class":
                i = self.skip_block(i + 1, "class", "endclass")
            elif s in ("function", "task", "config", "covergroup", "property", "sequence"):
                i = self.skip_block(i, s, BLOCKS[s])
            elif s == "import":
                j = self.skip_to_semi(i)
                for (x, y) in self.split_commas(i + 1, j - 1):
                    if x < y and self.s(x) not in self.file_imports:
                        self.file_imports.append(self.s(x))
                i = j
            elif s in ("extern", "bind", "export", "timeunit", "timeprecision",
                       "parameter", "localparam", "let"):
                i = self.skip_to_semi(i)
            else:
                i += 1
        return self.units

    def parse_unit(self, i):
        kw = self.s(i)
        f, line, cond = self.loc(i)
        if kw == "macromodule":
            kind = "module"
        elif kw == "primitive":
            kind = "udp"
        else:
            kind = kw
        endkw = BLOCKS[kw]
        i += 1
        while self.s(i) in ("static", "automatic"):
            i += 1
        if self.k(i) != "id":
            return i
        unit = Unit(self.s(i), kind, f, line, cond)
        unit.imports = list(self.file_imports)
        i += 1
        if kind == "package":
            i = self.skip_to_semi(i)
            i = self.parse_body(unit, i, endkw)
            self.units.append(unit)
            return i
        while self.s(i) == "import":
            j = self.skip_to_semi(i)
            self.record_imports(unit, i + 1, j - 1)
            i = j
        if self.s(i) == "#" and self.s(i + 1) == "(":
            e = self.match_group(i + 1)
            self.parse_param_list(i + 2, e - 1, unit, True)
            i = e
        if self.s(i) == "(":
            e = self.match_group(i)
            self.parse_port_list(unit, i + 1, e - 1)
            i = e
        i = self.skip_to_semi(i)
        i = self.parse_body(unit, i, endkw)
        unit.inst_count = len(unit.instances)
        self.units.append(unit)
        return i

    def record_imports(self, unit, a, b):
        for (x, y) in self.split_commas(a, b):
            if x < y:
                pkg = self.s(x)
                if pkg not in unit.imports:
                    unit.imports.append(pkg)

    # -- ports ----------------------------------------------------------------
    def parse_port_list(self, unit, a, b):
        items = [it for it in self.split_commas(a, b) if it[0] < it[1]]
        toks = self.toks
        ansi = False
        for (x, y) in items:
            if toks[x][1] in DIRECTIONS or (y - x) > 1 and toks[x][1] != ".":
                ansi = True
                break
            if y - x == 1 and toks[x][1] in ("interface",):
                ansi = True
                break
        unit.ansi = ansi
        if not ansi:
            for (x, y) in items:
                if toks[x][1] == "." and x + 1 < y:
                    name = toks[x + 1][1]
                elif toks[x][1] == "{":
                    name = tjoin(toks[x:y])
                else:
                    name = toks[x][1]
                f, line, cond = self.loc(x)
                unit.ports.append(Port(name, None, "", file=f, line=line, cond=cond))
            return
        prev = None
        for (x, y) in items:
            i = x
            direction = None
            if toks[i][1] in DIRECTIONS:
                direction = toks[i][1]
                i += 1
            ts, te, ni, unpacked, default = self.split_decl_item(i, y)
            if ni < i:
                continue
            name = toks[ni][1]
            f, line, cond = self.loc(ni)
            p = Port(name, direction, file=f, line=line, cond=cond, unpacked=unpacked,
                     default=default)
            if te > ts:
                # interface port?  name.modport  or  'interface' [.modport]
                if (te - ts == 3 and toks[ts + 1][1] == "." and toks[ts][0] == "id"
                        and direction is None):
                    p.is_interface = True
                    p.dtype = toks[ts][1]
                    p.modport = toks[ts + 2][1]
                elif toks[ts][1] == "interface":
                    p.is_interface = True
                    p.dtype = "interface"
                    if te - ts == 3:
                        p.modport = toks[ts + 2][1]
                else:
                    tt = [t for t in toks[ts:te] if t[1] != "var"]
                    bt, packed = self.parse_type_list(tt)
                    p.dtype = bt
                    p.packed = packed
                    if direction is None:
                        if prev is not None and prev.direction is not None:
                            p.direction = prev.direction
                        # else: maybe interface typed port (resolved when linking)
            else:
                if direction is None and prev is not None:
                    p.direction = prev.direction
                    p.dtype = prev.dtype
                    p.packed = list(prev.packed)
                    p.is_interface = prev.is_interface
                    p.modport = prev.modport
            unit.ports.append(p)
            prev = p

    def parse_type_list(self, tt):
        base = []
        packed = []
        i = 0
        while i < len(tt):
            t = tt[i]
            if t[1] == "[":
                depth = 0
                j = i
                while j < len(tt):
                    if tt[j][1] == "[":
                        depth += 1
                    elif tt[j][1] == "]":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                packed.append(tjoin(tt[i:j + 1]))
                i = j + 1
                continue
            base.append(t)
            i += 1
        return tjoin(base), packed

    def parse_port_decl(self, unit, i):
        """Non-ANSI body port declaration: input [3:0] a, b;"""
        j = self.skip_to_semi(i)
        direction = self.s(i)
        items = self.split_commas(i + 1, j - 1)
        dtype = ""
        packed = []
        first = True
        for (x, y) in items:
            if x >= y:
                continue
            ts, te, ni, unpacked, default = self.split_decl_item(x, y)
            if first:
                tt = [t for t in self.toks[ts:te] if t[1] != "var"]
                dtype, packed = self.parse_type_list(tt)
                first = False
            name = self.s(ni)
            f, line, cond = self.loc(ni)
            p = unit.port(name)
            if p is None:
                p = Port(name)
                unit.ports.append(p)
            p.direction = direction
            p.dtype = dtype
            p.packed = list(packed)
            p.unpacked = unpacked
            p.file, p.line, p.cond = f, line, cond or p.cond
        return j

    # -- body -----------------------------------------------------------------
    def parse_body(self, unit, i, endkw):
        n = self.n
        toks = self.toks
        frames = []  # ['begin', label] or ['case', state]
        is_iface = unit.kind == "interface"
        while i < n:
            t = toks[i]
            k, s = t[0], t[1]
            if k == "id" and s == endkw:
                unit.end_line = t[2]
                i += 1
                if self.s(i) == ":":
                    i += 2
                return i
            if k == "id" and s in END_UNIT:
                self.warnings.append((unit.file, t[2], "%s ended by %s" % (unit.name, s)))
                return i
            # generate-case item labels
            if frames and frames[-1][0] == "case" and frames[-1][1] == "label":
                if s == "endcase":
                    frames.pop()
                    i += 1
                    continue
                if s == "default":
                    i += 1
                    if self.s(i) == ":":
                        i += 1
                    frames[-1][1] = "item"
                    continue
                while i < n and not (toks[i][1] == ":" and toks[i][0] == "op"):
                    if toks[i][0] == "op" and toks[i][1] in OPEN:
                        i = self.match_group(i)
                    else:
                        i += 1
                i += 1
                frames[-1][1] = "item"
                continue
            if k != "id":
                i += 1
                continue

            done = True
            if s in DIRECTIONS:
                i = self.parse_port_decl(unit, i)
            elif s in ("parameter", "localparam"):
                j = self.skip_to_semi(i)
                self.parse_param_list(i, j - 1, unit, False)
                i = j
            elif s == "typedef":
                i = self.parse_typedef(i, unit.typedefs, unit.name)
            elif s == "import":
                j = self.skip_to_semi(i)
                self.record_imports(unit, i + 1, j - 1)
                i = j
            elif s == "modport":
                i = self.parse_modport(unit, i)
            elif s in PROCEDURAL:
                j = self.skip_stmt(i + 1)
                if s not in ("initial", "final") and unit.kind in ("module", "program", "interface"):
                    self.record_always(unit, s, i, j, frames)
                i = j
            elif s == "assign":
                j = self.skip_to_semi(i)
                if unit.kind in ("module", "program", "interface"):
                    self.record_assign(unit, i + 1, j - 1, frames)
                i = j
            elif s in ASSERTIONS:
                i = self.skip_assertion(i)
            elif s == "default" and self.s(i + 1) == "clocking":
                if self.k(i + 2) == "id" and self.s(i + 3) == ";":
                    i = i + 4
                else:
                    i = self.skip_block(i + 1, "clocking", "endclocking")
            elif s == "virtual" and self.s(i + 1) == "class":
                i = self.skip_block(i + 1, "class", "endclass")
            elif s == "interface" and self.s(i + 1) == "class":
                i = self.skip_block(i + 1, "class", "endclass")
            elif s in ("module", "macromodule", "interface", "program"):
                # a design unit declared inside this one: read it as a unit of its own
                i = self.parse_unit(i)
            elif s in BLOCKS:
                i = self.skip_block(i, s, BLOCKS[s])
            elif s in SKIP_TO_SEMI:
                i = self.skip_to_semi(i)
            elif s in ("generate", "endgenerate"):
                i += 1
                done = False
            elif s == "begin":
                label = ""
                i += 1
                if self.s(i) == ":":
                    label = self.s(i + 1)
                    i += 2
                frames.append(["begin", label, self.loop_next])
                self.loop_next = False
                done = False
            elif s == "end":
                i += 1
                if self.s(i) == ":":
                    i += 2
                while frames and frames[-1][0] != "begin":
                    frames.pop()
                if frames:
                    frames.pop()
            elif s in ("if", "for", "while"):
                if s == "for":
                    self.loop_next = True
                i += 1
                if self.s(i) == "(":
                    i = self.match_group(i)
                done = False
            elif s == "else":
                i += 1
                done = False
            elif s == "case":
                i += 1
                if self.s(i) == "(":
                    i = self.match_group(i)
                frames.append(["case", "label"])
                done = False
            elif s == "endcase":
                while frames and frames[-1][0] != "case":
                    frames.pop()
                if frames:
                    frames.pop()
                i += 1
            elif s in GATES:
                i = self.parse_gate(unit, i, frames)
            elif s in NET_TYPES or s in DATA_TYPES or s in DECL_PREFIX:
                i = self.parse_data_decl(unit, i, is_iface)
            elif s in KEYWORDS and s not in CONFIG_ONLY:
                i = self.skip_to_semi(i)
            elif self.s(i + 1) == ":" and self.k(i + 1) == "op":
                # statement / block label
                if self.s(i + 2) == "begin":
                    i += 2
                    label = s
                    i += 1
                    frames.append(["begin", label, self.loop_next])
                    self.loop_next = False
                    done = False
                else:
                    i += 2
                    done = False
            else:
                i = self.parse_instance_or_decl(unit, i, frames, is_iface)
            if done:
                self.loop_next = False
            if done and frames and frames[-1][0] == "case" and frames[-1][1] == "item":
                frames[-1][1] = "label"
        return i

    def gen_path(self, frames):
        """Generate-block path; '[*]' marks a for-loop body (repeated per iteration)."""
        parts = [(f[1] or "gen") + ("[*]" if len(f) > 2 and f[2] else "")
                 for f in frames if f[0] == "begin"]
        if self.loop_next:          # loop body without begin/end
            parts.append("for[*]")
        return ".".join(parts)

    def parse_instance_or_decl(self, unit, i, frames, is_iface):
        toks = self.toks
        start = i
        j = i + 1
        while self.s(j) == "::" and self.k(j + 1) == "id":
            j += 2
        type_name = tjoin(toks[start:j])
        params = []
        is_inst = False
        if self.s(j) == "#":
            is_inst = True
            j += 1
            if self.s(j) == "(":
                e = self.match_group(j)
                params = self.parse_connections(j + 1, e - 1)
                j = e
            else:
                params = [(None, self.s(j))]
                j += 1
        if self.k(j) == "id" and (self.s(j) not in KEYWORDS or self.s(j) in CONFIG_ONLY):
            # instance name, optional array dims, then '('
            k = j + 1
            while self.s(k) == "[":
                k = self.match_group(k)
            if self.s(k) == "(":
                return self.parse_instances(unit, type_name, params, j, frames, False)
            if is_inst:
                return self.skip_to_semi(j)
            return self.parse_data_decl(unit, start, is_iface)
        if self.s(j) == "(" and not is_inst and self.k(start) == "id" and start == i \
                and "::" not in type_name and not type_name.startswith("`"):
            # nameless UDP instance:  my_udp (o, a, b);
            return self.parse_instances(unit, type_name, params, j, frames, False)
        if self.s(j) == "[" and not is_inst:
            return self.parse_data_decl(unit, start, is_iface)
        return self.skip_to_semi(j)

    def parse_instances(self, unit, type_name, params, j, frames, is_gate):
        """j at first instance name (or at '(' for unnamed); parse until ';'."""
        toks = self.toks
        n = self.n
        gen = self.gen_path(frames)
        count = 0
        while j < n:
            name = ""
            array = ""
            if self.k(j) == "id" and self.s(j) != "(":
                name = self.s(j)
                at = j
                j += 1
                a0 = j
                while self.s(j) == "[":
                    j = self.match_group(j)
                if j > a0:
                    array = tjoin(toks[a0:j])
            else:
                at = j
            if self.s(j) != "(":
                return self.skip_to_semi(j)
            e = self.match_group(j)
            conns = self.parse_connections(j + 1, e - 1)
            f, line, cond = self.loc(at)
            if not name:
                name = "%s_%d" % (type_name, len(unit.instances))
            unit.instances.append(Instance(type_name, name, params, conns, array, gen,
                                           is_gate, f, line, cond))
            count += 1
            j = e
            if self.s(j) == ",":
                j += 1
                continue
            if self.s(j) == ";":
                return j + 1
            # no ';' (often a macro that ends with one): don't eat the next statement
            if self.k(j) == "id":
                f, line, _c = self.loc(j - 1)
                self.warnings.append((f, line, "missing ';' after instance %s" % name))
                return j
            return self.skip_to_semi(j)
        return n

    def parse_gate(self, unit, i, frames):
        gate = self.s(i)
        j = i + 1
        if self.s(j) == "(":
            # strength spec?  ( strong0, weak1 )
            inner = self.s(j + 1)
            if inner.endswith("0") or inner.endswith("1") or inner in ("highz", "supply", "strong", "pull", "weak"):
                if inner in ("supply0", "supply1", "strong0", "strong1", "pull0", "pull1",
                             "weak0", "weak1", "highz0", "highz1", "small", "medium", "large"):
                    j = self.match_group(j)
        if self.s(j) == "#":
            j += 1
            if self.s(j) == "(":
                j = self.match_group(j)
            else:
                j += 1
        return self.parse_instances(unit, gate, [], j, frames, True)

    def parse_data_decl(self, unit, i, keep):
        """Net / variable declaration; records interface signals and fills in
        non-ANSI port types."""
        j = self.skip_to_semi(i)
        if not keep and unit.ansi:
            return j
        items = self.split_commas(i, j - 1)
        toks = self.toks
        dtype = ""
        packed = []
        first = True
        for (x, y) in items:
            if x >= y:
                continue
            ts, te, ni, unpacked, default = self.split_decl_item(x, y)
            if ni < x or toks[ni][0] != "id":
                continue
            if first:
                tt = [t for t in toks[ts:te] if t[1] not in DECL_PREFIX]
                dtype, packed = self.parse_type_list(tt)
                first = False
            name = toks[ni][1]
            if not unit.ansi:
                p = unit.port(name)
                if p is not None:
                    if not p.packed and packed:
                        p.packed = list(packed)
                    if dtype and (not p.dtype or p.dtype in NET_TYPES):
                        p.dtype = dtype
                    continue
            if keep:
                f, line, cond = self.loc(ni)
                unit.signals.append(Port(name, None, dtype, list(packed), unpacked,
                                         file=f, line=line, cond=cond, default=default))
        return j

    def parse_modport(self, unit, i):
        j = self.skip_to_semi(i)
        for (x, y) in self.split_commas(i + 1, j - 1):
            if x >= y or self.k(x) != "id":
                continue
            mp_name = self.s(x)
            sigs = []
            if self.s(x + 1) == "(":
                e = self.match_group(x + 1)
                direction = None
                for (a, b) in self.split_commas(x + 2, e - 1):
                    if a >= b:
                        continue
                    w = self.s(a)
                    if w in DIRECTIONS:
                        direction = w
                        a += 1
                    elif w in ("import", "export", "clocking"):
                        direction = w
                        a += 1
                    if a >= b:
                        continue
                    if self.s(a) == "." and a + 1 < b:
                        sigs.append((direction, self.s(a + 1)))
                    elif direction in ("import", "export"):
                        sigs.append((direction, tjoin(self.toks[a:b])))
                    else:
                        sigs.append((direction, self.s(a)))
            unit.modports[mp_name] = sigs
        return j

    # -- typedefs -------------------------------------------------------------
    def parse_typedef(self, i, store, scope):
        j = self.skip_to_semi(i)
        toks = self.toks
        a = i + 1
        b = j - 1
        f, line, _c = self.loc(i)
        if a >= b:
            return j
        w = self.s(a)
        if w in ("struct", "union"):
            k = a + 1
            packed = False
            while k < b and self.s(k) != "{":
                if self.s(k) == "packed":
                    packed = True
                k += 1
            if k >= b:
                return j
            e = self.match_group(k)
            members = self.parse_members(k + 1, e - 1)
            name = self.s(e) if e < b else ""
            if name:
                store.append(Typedef(name, w, packed, members, scope=scope, file=f, line=line))
            return j
        if w == "enum":
            k = a + 1
            while k < b and self.s(k) != "{":
                k += 1
            base = tjoin(toks[a + 1:k]) or "int"
            if k >= b:
                return j
            e = self.match_group(k)
            items = []
            for (x, y) in self.split_commas(k + 1, e - 1):
                if x < y:
                    items.append(tjoin(toks[x:y]))
            name = self.s(e) if e < b else ""
            if name:
                store.append(Typedef(name, "enum", True, base=base, items=items, scope=scope,
                                     file=f, line=line))
            return j
        if w in ("class", "interface") or b - a == 1:
            return j  # forward declaration
        ts, te, ni, unpacked, default = self.split_decl_item(a, b)
        if ni <= a:
            return j
        tt = list(toks[ts:te])
        base, packed = self.parse_type_list(tt)
        td = Typedef(self.s(ni), "alias", base=(base + " " + "".join(packed)).strip(),
                     scope=scope, file=f, line=line)
        td.members = []
        if unpacked:
            td.base += " " + "".join(unpacked)
        store.append(td)
        return j

    def parse_members(self, a, b):
        members = []
        i = a
        toks = self.toks
        while i < b:
            # find ';' at depth 0 within [i, b)
            j = i
            while j < b:
                if toks[j][0] == "op":
                    if toks[j][1] in OPEN:
                        j = self.match_group(j)
                        continue
                    if toks[j][1] == ";":
                        break
                j += 1
            first = True
            dtype, packed = "", []
            for (x, y) in self.split_commas(i, j):
                if x >= y:
                    continue
                ts, te, ni, unpacked, default = self.split_decl_item(x, y)
                if ni < x:
                    continue
                if first:
                    tt = [t for t in toks[ts:te] if t[1] not in ("rand", "randc")]
                    if tt and tt[0][1] in ("struct", "union"):
                        # nested anonymous struct: keep as text
                        dtype, packed = tjoin(tt), []
                    else:
                        dtype, packed = self.parse_type_list(tt)
                    first = False
                members.append((dtype, list(packed), toks[ni][1], unpacked))
            i = j + 1
        return members



ASSIGN_OPS = frozenset(("=", "<=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=",
                        ">>=", "<<<=", ">>>="))
_SEGMENT_BREAKS = frozenset(("begin", "end", "else", "fork", "join", "join_any", "join_none",
                             "endcase", "default"))
_CONTROL = frozenset(("if", "case", "casez", "casex", "while", "for", "foreach", "repeat",
                      "wait", "randcase"))
_PASS_OPS = frozenset(("[", "]", ":", "{", "}", ",", ".", "+:", "-:", "::"))


def _logic_methods():
    """Methods that turn assigns / always blocks into read and write sets."""

    def ids(self, a, b):
        """Base identifiers in toks[a:b] -> (outside brackets, inside brackets)."""
        toks = self.toks
        out, inside = [], []
        depth = 0
        for k in range(a, b):
            t = toks[k]
            s = t[1]
            if t[0] == "op":
                if s == "[":
                    depth += 1
                elif s == "]":
                    depth -= 1
                continue
            if t[0] != "id" or s in KEYWORDS or s.startswith("`"):
                continue
            prev = toks[k - 1][1] if k > a else ""
            nxt = toks[k + 1][1] if k + 1 < b else ""
            if prev in (".", "::") or nxt in ("::", "(", "'"):
                continue
            (inside if depth > 0 else out).append(s)
        return out, inside

    def segment(self, a, b, reads, writes):
        """One procedural statement: [label :] lhs op rhs, or anything else."""
        toks = self.toks
        if a >= b:
            return
        op = None
        label_end = a
        k = a
        while k < b:
            t = toks[k]
            if t[0] == "op":
                if t[1] in OPEN:
                    k = self.match_group(k)
                    continue
                if t[1] == ":" and op is None:
                    label_end = k + 1
                elif t[1] in ASSIGN_OPS:
                    op = k
                    break
            k += 1
        if label_end > a:
            o, i_ = self.ids(a, label_end)
            reads.extend(o + i_)
        if op is None:
            o, i_ = self.ids(label_end, b)
            if any(toks[x][1] in ("++", "--") for x in range(label_end, b)):
                writes.extend(o)
            reads.extend(o + i_)
            return
        lo, li = self.ids(label_end, op)
        writes.extend(lo)
        reads.extend(li)
        if toks[op][1] not in ("=", "<="):
            reads.extend(lo)
        ro, ri = self.ids(op + 1, b)
        reads.extend(ro + ri)

    def analyze_proc(self, a, b):
        """Reads/writes/clocks of procedural code toks[a:b]."""
        toks = self.toks
        reads, writes, clocks = [], [], []
        seg = a
        k = a
        while k < b:
            t = toks[k]
            s = t[1]
            if t[0] == "op":
                if s in OPEN:
                    k = self.match_group(k)
                    continue
                if s == ";":
                    self.segment(seg, k, reads, writes)
                    seg = k + 1
                elif s == "@":
                    self.segment(seg, k, reads, writes)
                    k += 1
                    if self.s(k) == "(":
                        e = self.match_group(k)
                        for x in range(k + 1, e - 1):
                            if toks[x][1] in ("posedge", "negedge") and x + 1 < e and toks[x + 1][0] == "id":
                                clocks.append(toks[x + 1][1])
                        o, i_ = self.ids(k + 1, e - 1)
                        reads.extend(o + i_)
                        k = e
                    elif self.s(k) == "*":
                        k += 1
                    elif self.k(k) == "id":
                        reads.append(self.s(k))
                        k += 1
                    seg = k
                    continue
                elif s in ("#", "##"):
                    self.segment(seg, k, reads, writes)
                    k += 1
                    k = self.match_group(k) if self.s(k) == "(" else k + 1
                    seg = k
                    continue
                k += 1
                continue
            if t[0] == "id":
                if s in _SEGMENT_BREAKS:
                    self.segment(seg, k, reads, writes)
                    k += 1
                    if s in ("begin", "end", "default") and self.s(k) == ":":
                        k += 1 if s == "default" else 2
                    seg = k
                    continue
                if s in _CONTROL or s in ("unique", "unique0", "priority"):
                    self.segment(seg, k, reads, writes)
                    k += 1
                    if self.s(k) == "(":
                        e = self.match_group(k)
                        o, i_ = self.ids(k + 1, e - 1)
                        reads.extend(o + i_)
                        k = e
                    seg = k
                    continue
            k += 1
        self.segment(seg, b, reads, writes)
        return _uniq(reads), _uniq(writes), _uniq(clocks)

    def record_always(self, unit, kw, i, j, frames):
        toks = self.toks
        a = i + 1
        kind = {"always_ff": "ff", "always_latch": "latch", "always_comb": "comb"}.get(kw)
        if kind is None:
            kind = "comb"
            if self.s(a) == "@" and self.s(a + 1) == "(":
                e = self.match_group(a + 1)
                if any(toks[x][1] in ("posedge", "negedge") for x in range(a + 2, e)):
                    kind = "ff"
        # block label:  always_ff @(...) begin : name
        label = kw
        for k in range(a, min(j, a + 40)):
            if toks[k][1] == "begin" and self.s(k + 1) == ":":
                label = self.s(k + 2)
                break
        reads, writes, clocks = self.analyze_proc(a, j)
        f, line, cond = self.loc(i)
        unit.logic.append(Logic(kind, label, reads, writes, clocks,
                                tjoin(toks[i:min(j, i + 24)]), self.gen_path(frames), f, line, cond))

    def record_assign(self, unit, a, b, frames):
        toks = self.toks
        if self.s(a) == "(":            # drive strength
            a = self.match_group(a)
        if self.s(a) == "#":            # delay
            a += 1
            a = self.match_group(a) if self.s(a) == "(" else a + 1
        gen = self.gen_path(frames)
        for (x, y) in self.split_commas(a, b):
            eq = None
            k = x
            while k < y:
                if toks[k][0] == "op":
                    if toks[k][1] in OPEN:
                        k = self.match_group(k)
                        continue
                    if toks[k][1] == "=":
                        eq = k
                        break
                k += 1
            if eq is None:
                continue
            lo, li = self.ids(x, eq)
            ro, ri = self.ids(eq + 1, y)
            rhs = toks[eq + 1:y]
            depth = 0
            plain = True
            literal_outside = False
            for t in rhs:
                if t[1] == "[":
                    depth += 1
                elif t[1] == "]":
                    depth -= 1
                elif depth == 0:
                    if t[0] == "op" and t[1] not in _PASS_OPS:
                        plain = False
                    elif t[0] in ("num", "str", "sys"):
                        literal_outside = True
            if not ro:
                kind = "const"
            elif plain and not literal_outside:
                kind = "pass"
            else:
                kind = "assign"
            f, line, cond = self.loc(x)
            text = tjoin(toks[x:y])
            if len(text) > 120:
                text = text[:117] + "..."
            lg = Logic(kind, "assign", _uniq(ro + ri + li), _uniq(lo), (), text, gen, f, line, cond)
            lg.sel = tuple(x for x in _uniq(ri + li) if x not in ro)
            unit.logic.append(lg)

    return ids, segment, analyze_proc, record_always, record_assign


def _uniq(seq):
    seen = set()
    out = []
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


(Parser.ids, Parser.segment, Parser.analyze_proc, Parser.record_always,
 Parser.record_assign) = _logic_methods()


def parse_tokens(tokens, ctxs):
    p = Parser(tokens, ctxs)
    units = p.parse()
    return units, p.unit_typedefs, p.warnings
