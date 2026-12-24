"""Tkinter GUI for rtlgraph."""

import json
import math
import os
import queue
import re
import sys
import threading
import time
import traceback

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

from . import __version__
from .expr import show
from .filelist import parse_args
from .generate import GENERATORS, Generator
from .project import Design, default_cache_dir
from .model import Instance, Logic
from .view import Pin, group_instances, instance_pins, short_path, unit_pins

KIND_STYLE = {
    # kind: (fill, outline, title colour)
    "module": ("#e8f0fc", "#3b6fb6", "#1d3f73"),
    "program": ("#f1e8fc", "#7a4fb6", "#47257a"),
    "checker": ("#f1e8fc", "#7a4fb6", "#47257a"),
    "interface": ("#e6f5e4", "#3a8f3a", "#1f5c1f"),
    "udp": ("#fdeee3", "#c0703a", "#7a3f15"),
    "gate": ("#fff6d6", "#b58b00", "#6e5400"),
    "unresolved": ("#f0f0f0", "#8a8a8a", "#555555"),
    "skipped": ("#f7f7f7", "#b0b0b0", "#777777"),
    "group": ("#eef2f7", "#5b7088", "#2c3e50"),
    # internal logic
    "logic_assign": ("#f5f3ff", "#8b5cf6", "#5b21b6"),
    "logic_comb": ("#f5f3ff", "#8b5cf6", "#5b21b6"),
    "logic_latch": ("#f5f3ff", "#8b5cf6", "#5b21b6"),
    "logic_ff": ("#ecfeff", "#0e7490", "#155e75"),
    "logic_pass": ("#ffffff", "#6b7280", "#374151"),
    "logic_const": ("#ffffff", "#6b7280", "#374151"),
}
LOGIC_MERGE = 60          # more logic elements than this -> one cloud per kind
DIR_COLOUR = {"input": "#1f6fd1", "output": "#c2410c", "inout": "#7c3aed",
              "interface": "#2e8b2e", "?": "#777777"}
HILITE = "#e11d48"
PARENT_FILL = "#fbfcfe"
GROUP_THRESHOLD = 250    # more instances than this -> group by type
MAX_PINS_SIDE = 48
SRC_TYPES = [("SystemVerilog / Verilog", "*.sv *.v *.svh *.vh *.vg *.vo"), ("All files", "*.*")]
SESSION_FILE = os.path.join(os.path.expanduser("~"), ".rtlgraph_session.json")

SV_KEYWORDS_RE = re.compile(
    r"\b(module|endmodule|interface|endinterface|package|endpackage|input|output|inout|"
    r"logic|wire|reg|bit|int|integer|parameter|localparam|typedef|struct|union|enum|packed|"
    r"assign|always|always_ff|always_comb|always_latch|initial|begin|end|if|else|case|endcase|"
    r"for|generate|endgenerate|genvar|function|endfunction|task|endtask|modport|import|signed|"
    r"unsigned|posedge|negedge|primitive|endprimitive|table|endtable)\b")
SV_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
SV_DIRECTIVE_RE = re.compile(r"`\w+")


def _mono_family(root):
    fams = set(tkfont.families(root))
    for f in ("Consolas", "DejaVu Sans Mono", "Liberation Mono", "Menlo", "Monaco",
              "Courier New", "Courier"):
        if f in fams:
            return f
    return "TkFixedFont"


def _ui_family(root):
    fams = set(tkfont.families(root))
    for f in ("Segoe UI", "DejaVu Sans", "Liberation Sans", "Helvetica", "Arial"):
        if f in fams:
            return f
    return "TkDefaultFont"


class Fonts(object):
    """Pixel-sized fonts cached by (role, size)."""

    def __init__(self, root):
        self.root = root
        self.mono = _mono_family(root)
        self.ui = _ui_family(root)
        self.cache = {}

    def get(self, px, bold=False, mono=True):
        px = max(4, int(round(px)))
        key = (px, bold, mono)
        f = self.cache.get(key)
        if f is None:
            f = tkfont.Font(root=self.root, family=self.mono if mono else self.ui, size=-px,
                            weight="bold" if bold else "normal")
            self.cache[key] = f
        return f


class Box(object):
    """Layout of one child box (model units, zoom 1)."""
    __slots__ = ("idx", "inst", "group", "unit", "kind", "pins", "left", "right", "w", "h",
                 "x", "y", "lw", "rw", "title", "sub", "col", "row",
                 "logic", "py0")


class App(object):
    def __init__(self, root, args=None, top=None, use_cache=True, forced=None):
        self.root = root
        self.use_cache = use_cache
        self.initial_forced = dict(forced or {})
        self.design = None
        self.args = list(args or [])
        self.want_top = top
        self.zoom = 1.0
        self.path = []           # [(label, unit name)] from the root of navigation
        self.focus = None        # ('unit', name) or ('inst', Box)
        self.history = []
        self.q = queue.Queue()
        self.busy = False
        self.fonts = Fonts(root)
        self.show_labels = tk.BooleanVar(value=True)
        self.show_wires = tk.BooleanVar(value=False)
        self.show_logic = tk.BooleanVar(value=True)
        self.group_mode = tk.BooleanVar(value=True)
        self.auto_apply = tk.BooleanVar(value=True)
        self.show_guards = tk.BooleanVar(value=False)
        self.gen_vars = {}
        self.gen_results = {}
        self.boxes = []
        self.pin_items = {}      # canvas item -> (box index or -1, Pin, x, y, side)
        self.box_items = {}      # canvas item -> box index
        self.hl_items = []
        self.hl_key = None       # (box index, pin name, side) of the highlighted net, kept across redraws
        self.tip_items = []
        self._drag = None
        self._zoom_job = None
        self._zoom_anchor = None
        self._T = (0.0, 0.0)     # on-screen offset after a quick (unsettled) zoom
        self.tree_nodes = {}     # hierarchy iid -> (unit name, path)

        root.title("rtlgraph %s" % __version__)
        root.geometry("1500x900")
        self._style()
        self._menu()
        self._layout()
        self._bindings()
        root.after(100, self._poll)
        if self.args:
            root.after(50, lambda: self.load(self.args))
        else:
            self._welcome()

    # ------------------------------------------------------------------ UI
    def _style(self):
        st = ttk.Style(self.root)
        try:
            if sys.platform.startswith("win"):
                st.theme_use("vista")
            elif "clam" in st.theme_names():
                st.theme_use("clam")
        except tk.TclError:
            pass
        st.configure("Treeview", rowheight=22)
        st.configure("Crumb.TButton", padding=(4, 1))

    def _menu(self):
        m = tk.Menu(self.root)
        f = tk.Menu(m, tearoff=0)
        f.add_command(label="Open files...", accelerator="Ctrl+O", command=self.open_files)
        f.add_command(label="Open filelist (.f)...", command=self.open_filelist)
        f.add_command(label="Open folder...", command=self.open_folder)
        f.add_command(label="Add include dir...", command=self.add_incdir)
        f.add_command(label="Skip list (.rtlgraphignore)...", command=self.edit_skip_list)
        f.add_separator()
        f.add_command(label="Reload", accelerator="F5", command=self.reload)
        f.add_separator()
        f.add_command(label="Save session...", command=self.save_session)
        f.add_command(label="Load session...", command=self.load_session)
        f.add_separator()
        f.add_command(label="Export view as PostScript...", command=self.export_ps)
        f.add_command(label="Export TikZ symbol of module...", command=self.export_tikz)
        f.add_separator()
        f.add_command(label="Quit", accelerator="Ctrl+Q", command=self.root.destroy)
        m.add_cascade(label="File", menu=f)
        v = tk.Menu(m, tearoff=0)
        v.add_command(label="Up one level", accelerator="Backspace", command=self.go_up)
        v.add_command(label="Back", accelerator="Alt+Left", command=self.go_back)
        v.add_separator()
        v.add_command(label="Zoom in", accelerator="+ / wheel", command=lambda: self.quick_zoom(1.25))
        v.add_command(label="Zoom out", accelerator="- / wheel", command=lambda: self.quick_zoom(1 / 1.25))
        v.add_command(label="Fit", accelerator="F / 0", command=self.fit)
        v.add_command(label="Actual size", accelerator="1", command=lambda: self.set_zoom(1.0))
        v.add_separator()
        v.add_checkbutton(label="Net labels on pins", variable=self.show_labels, command=self.redraw)
        v.add_checkbutton(label="Draw wires", variable=self.show_wires, command=self.redraw)
        v.add_checkbutton(label="Internal logic (assigns, always blocks)", variable=self.show_logic,
                          command=self.redraw)
        v.add_checkbutton(label="Group large modules by type", variable=self.group_mode, command=self.redraw)
        m.add_cascade(label="View", menu=v)
        h = tk.Menu(m, tearoff=0)
        h.add_command(label="How to use", command=self._help)
        m.add_cascade(label="Help", menu=h)
        self.root.config(menu=m)

    def _layout(self):
        # toolbar
        tb = ttk.Frame(self.root, padding=(6, 4))
        tb.pack(side="top", fill="x")
        ttk.Button(tb, text="\u2190 Back", width=7, command=self.go_back).pack(side="left")
        ttk.Button(tb, text="\u2191 Up", width=6, command=self.go_up).pack(side="left", padx=(2, 8))
        self.crumbs = ttk.Frame(tb)
        self.crumbs.pack(side="left", fill="x", expand=True)
        ttk.Checkbutton(tb, text="Net labels", variable=self.show_labels, command=self.redraw).pack(side="right")
        ttk.Checkbutton(tb, text="Logic", variable=self.show_logic, command=self.redraw).pack(side="right", padx=(6, 0))
        ttk.Checkbutton(tb, text="Wires", variable=self.show_wires, command=self.redraw).pack(side="right", padx=6)
        ttk.Button(tb, text="100%", width=5, command=lambda: self.set_zoom(1.0)).pack(side="right", padx=2)
        ttk.Button(tb, text="Fit", width=4, command=self.fit).pack(side="right", padx=2)
        ttk.Button(tb, text="+", width=3, command=lambda: self.quick_zoom(1.25)).pack(side="right")
        self.zoom_label = ttk.Label(tb, text="100%", width=6, anchor="center")
        self.zoom_label.pack(side="right")
        ttk.Button(tb, text="\u2212", width=3, command=lambda: self.quick_zoom(1 / 1.25)).pack(side="right")

        # status bar
        sb = ttk.Frame(self.root, padding=(6, 2))
        sb.pack(side="bottom", fill="x")
        self.status = ttk.Label(sb, text="Ready")
        self.status.pack(side="left", fill="x", expand=True)
        self.progress = ttk.Progressbar(sb, length=220, mode="determinate")
        self.progress.pack(side="right")

        pw = ttk.Panedwindow(self.root, orient="horizontal")
        pw.pack(fill="both", expand=True)
        self.left = ttk.Notebook(pw, width=320)
        center = ttk.Frame(pw)
        self.right = ttk.Notebook(pw, width=470)
        pw.add(self.left, weight=0)
        pw.add(center, weight=1)
        pw.add(self.right, weight=0)

        self._build_hier_tab()
        self._build_modules_tab()
        self._build_defines_tab()
        self._build_files_tab()

        # canvas
        self.canvas = tk.Canvas(center, background="#ffffff", highlightthickness=0, confine=False)
        xs = ttk.Scrollbar(center, orient="horizontal", command=self.canvas.xview)
        ys = ttk.Scrollbar(center, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(xscrollcommand=xs.set, yscrollcommand=ys.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        center.rowconfigure(0, weight=1)
        center.columnconfigure(0, weight=1)

        self.info = ttk.Label(self.right, text="", anchor="w", justify="left", padding=(6, 4))
        self._build_ports_tab()
        self._build_params_tab()
        self._build_instances_tab()
        self._build_generate_tab()
        self._build_source_tab()

    def _tree(self, parent, columns, headings, widths, show="tree headings"):
        frame = ttk.Frame(parent)
        tv = ttk.Treeview(frame, columns=columns, show=show, selectmode="browse")
        ys = ttk.Scrollbar(frame, orient="vertical", command=tv.yview)
        xs = ttk.Scrollbar(frame, orient="horizontal", command=tv.xview)
        tv.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        for c, h, w in zip(("#0",) + tuple(columns), headings, widths):
            tv.heading(c, text=h, anchor="w")
            tv.column(c, width=w, minwidth=30, stretch=(c == "#0"), anchor="w")
        tv.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return frame, tv

    def _build_hier_tab(self):
        f = ttk.Frame(self.left)
        self.left.add(f, text="Hierarchy")
        fr, self.hier = self._tree(f, ("type",), ("Instance", "Module"), (190, 120))
        fr.pack(fill="both", expand=True)
        self.hier.bind("<<TreeviewOpen>>", self._hier_open)
        self.hier.bind("<<TreeviewSelect>>", self._hier_select)
        self.hier.tag_configure("iface", foreground="#1f5c1f")
        self.hier.tag_configure("unres", foreground="#888888")
        self.hier.tag_configure("gate", foreground="#6e5400")

    def _build_modules_tab(self):
        f = ttk.Frame(self.left)
        self.left.add(f, text="Modules")
        top = ttk.Frame(f, padding=(4, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Filter").pack(side="left")
        self.mod_filter = tk.StringVar()
        self.mod_filter_entry = ttk.Entry(top, textvariable=self.mod_filter)
        self.mod_filter_entry.pack(side="left", fill="x", expand=True, padx=4)
        self.mod_filter.trace_add("write", lambda *a: self.fill_modules())
        fr, self.mods = self._tree(f, ("kind", "file"), ("Name", "Kind", "File"), (170, 70, 120))
        fr.pack(fill="both", expand=True)
        self.mods.bind("<Double-1>", self._mods_open)
        self.mods.bind("<Return>", self._mods_open)
        self.mods.bind("<<TreeviewSelect>>", self._mods_select)

    def _build_defines_tab(self):
        f = ttk.Frame(self.left)
        self.left.add(f, text="Defines")
        top = ttk.Frame(f, padding=(4, 4))
        top.pack(fill="x")
        ttk.Label(top, text="Filter").pack(side="left")
        self.def_filter = tk.StringVar()
        ttk.Entry(top, textvariable=self.def_filter).pack(side="left", fill="x", expand=True, padx=4)
        self.def_filter.trace_add("write", lambda *a: self.fill_defines())
        fr, self.defs = self._tree(f, ("state", "value", "uses"),
                                   ("Macro", "State", "Value", "`ifdef uses"), (130, 80, 70, 50),
                                   show="tree headings")
        fr.pack(fill="both", expand=True)
        self.defs.tag_configure("forced", background="#fff3c4")
        self.defs.tag_configure("off", foreground="#999999")
        self.defs.bind("<Double-1>", lambda e: self.toggle_define())
        self.defs.bind("<space>", lambda e: self.toggle_define())
        self.defs.bind("<<TreeviewSelect>>", self._defs_select)
        bot = ttk.Frame(f, padding=(4, 4))
        bot.pack(fill="x")
        row1 = ttk.Frame(bot)
        row1.pack(fill="x")
        ttk.Label(row1, text="Value").pack(side="left")
        self.def_value = tk.StringVar()
        ttk.Entry(row1, textvariable=self.def_value, width=14).pack(side="left", fill="x", expand=True, padx=4)
        row2 = ttk.Frame(bot)
        row2.pack(fill="x", pady=(4, 0))
        ttk.Button(row2, text="Define", command=lambda: self.set_define("def")).pack(side="left")
        ttk.Button(row2, text="Undefine", command=lambda: self.set_define("undef")).pack(side="left", padx=2)
        ttk.Button(row2, text="As in source", command=lambda: self.set_define("clear")).pack(side="left")
        row3 = ttk.Frame(bot)
        row3.pack(fill="x", pady=(4, 0))
        ttk.Button(row3, text="New macro...", command=self.new_define).pack(side="left")
        ttk.Checkbutton(row3, text="Include guards", variable=self.show_guards,
                        command=self.fill_defines).pack(side="left", padx=6)
        row4 = ttk.Frame(bot)
        row4.pack(fill="x", pady=(4, 0))
        ttk.Checkbutton(row4, text="Re-parse on change", variable=self.auto_apply).pack(side="left")
        ttk.Button(row4, text="Apply", command=self.reload).pack(side="right")
        ttk.Label(f, text="Double-click a macro to flip it. Yellow rows override the source.",
                  foreground="#666666", wraplength=300, padding=(4, 2)).pack(fill="x")

    def _build_files_tab(self):
        f = ttk.Frame(self.left)
        self.left.add(f, text="Files")
        pw = ttk.Panedwindow(f, orient="vertical")
        pw.pack(fill="both", expand=True)
        fr, self.files = self._tree(pw, ("units", "ms"), ("File", "Units", "ms"), (200, 60, 50))
        pw.add(fr, weight=2)
        fr2, self.warns = self._tree(pw, ("msg",), ("Where", "Message"), (120, 300))
        pw.add(fr2, weight=1)
        self.files.bind("<Double-1>", self._files_open)
        self.warns.bind("<Double-1>", self._warn_open)

    def _build_ports_tab(self):
        f = ttk.Frame(self.right)
        self.right.add(f, text="Ports")
        self.port_info = ttk.Label(f, text="", anchor="w", justify="left", padding=(6, 4),
                                   wraplength=450)
        self.port_info.pack(fill="x")
        fr, self.ports = self._tree(f, ("dir", "type", "width", "net", "cond"),
                                    ("Port", "Dir", "Type", "Width", "Connected to", "`ifdef"),
                                    (130, 55, 120, 45, 110, 70))
        fr.pack(fill="both", expand=True)
        for d, c in DIR_COLOUR.items():
            self.ports.tag_configure(d, foreground=c)
        self.ports.tag_configure("member", foreground="#555555")
        self.ports.bind("<Double-1>", self._ports_dbl)
        btns = ttk.Frame(f, padding=(4, 4))
        btns.pack(fill="x")
        ttk.Button(btns, text="Copy port list", command=self.copy_ports).pack(side="left")
        ttk.Button(btns, text="Copy instantiation template", command=self.copy_inst_template).pack(side="left", padx=4)
        ttk.Button(btns, text="Open in canvas", command=self.open_focus).pack(side="right")

    def _build_params_tab(self):
        f = ttk.Frame(self.right)
        self.right.add(f, text="Params")
        fr, self.params = self._tree(f, ("kind", "type", "value", "eval"),
                                     ("Name", "Kind", "Type", "Value", "="),
                                     (120, 75, 70, 130, 60))
        fr.pack(fill="both", expand=True)
        self.params.tag_configure("local", foreground="#777777")
        self.params.tag_configure("over", foreground="#b45309")

    def _build_instances_tab(self):
        f = ttk.Frame(self.right)
        self.right.add(f, text="Instances")
        fr, self.insts = self._tree(f, ("type", "kind", "where"),
                                    ("Instance / port", "Module / net", "Kind", "Where"),
                                    (150, 130, 70, 110))
        fr.pack(fill="both", expand=True)
        self.insts.bind("<Double-1>", self._insts_open)
        self.insts.tag_configure("conn", foreground="#555555")
        ttk.Label(f, text="Double-click an instance to go into it.", foreground="#666666",
                  padding=(4, 2)).pack(fill="x")

    def _build_generate_tab(self):
        f = ttk.Frame(self.right)
        self.right.add(f, text="Generate")
        top = ttk.Frame(f, padding=(6, 6))
        top.pack(fill="x")
        self.gen_title = ttk.Label(top, text="Module: -", font=(self.fonts.ui, 10, "bold"))
        self.gen_title.grid(row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(top, text="Name prefix").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.gen_prefix = tk.StringVar()
        ttk.Entry(top, textvariable=self.gen_prefix, width=24).grid(row=1, column=1, sticky="w", pady=(4, 0))
        boxes = ttk.Frame(top)
        boxes.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        for i, (k, label) in enumerate(GENERATORS):
            v = tk.BooleanVar(value=k != "tikz")
            self.gen_vars[k] = v
            ttk.Checkbutton(boxes, text=label, variable=v).grid(row=i // 2, column=i % 2, sticky="w", padx=(0, 10))
        btn = ttk.Frame(top)
        btn.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(btn, text="Generate", command=self.do_generate).pack(side="left")
        ttk.Button(btn, text="Save all to folder...", command=self.save_all_generated).pack(side="left", padx=4)
        sel = ttk.Frame(f, padding=(6, 0))
        sel.pack(fill="x")
        ttk.Label(sel, text="Show").pack(side="left")
        self.gen_pick = ttk.Combobox(sel, state="readonly", width=34)
        self.gen_pick.pack(side="left", padx=4)
        self.gen_pick.bind("<<ComboboxSelected>>", lambda e: self._show_generated())
        ttk.Button(sel, text="Copy", command=self.copy_generated).pack(side="left")
        ttk.Button(sel, text="Save as...", command=self.save_generated).pack(side="left", padx=4)
        tf = ttk.Frame(f)
        tf.pack(fill="both", expand=True, padx=4, pady=4)
        self.gen_text = tk.Text(tf, wrap="none", font=(self.fonts.mono, 10), undo=False)
        ys = ttk.Scrollbar(tf, orient="vertical", command=self.gen_text.yview)
        xs = ttk.Scrollbar(tf, orient="horizontal", command=self.gen_text.xview)
        self.gen_text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.gen_text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        tf.rowconfigure(0, weight=1)
        tf.columnconfigure(0, weight=1)
        self._syntax_tags(self.gen_text)

    def _build_source_tab(self):
        f = ttk.Frame(self.right)
        self.right.add(f, text="Source")
        self.src_label = ttk.Label(f, text="", padding=(6, 4))
        self.src_label.pack(fill="x")
        tf = ttk.Frame(f)
        tf.pack(fill="both", expand=True, padx=4, pady=4)
        self.src_text = tk.Text(tf, wrap="none", font=(self.fonts.mono, 10))
        ys = ttk.Scrollbar(tf, orient="vertical", command=self.src_text.yview)
        xs = ttk.Scrollbar(tf, orient="horizontal", command=self.src_text.xview)
        self.src_text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.src_text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        tf.rowconfigure(0, weight=1)
        tf.columnconfigure(0, weight=1)
        self._syntax_tags(self.src_text)
        self.src_text.tag_configure("lineno", foreground="#9aa0a6")
        self.src_text.tag_configure("here", background="#fff3c4")

    def _syntax_tags(self, t):
        t.tag_configure("kw", foreground="#1d4ed8")
        t.tag_configure("cmt", foreground="#15803d")
        t.tag_configure("dir", foreground="#b45309")

    def _highlight(self, t, text, offset_line=1):
        for rx, tag in ((SV_KEYWORDS_RE, "kw"), (SV_DIRECTIVE_RE, "dir"), (SV_COMMENT_RE, "cmt")):
            for m in rx.finditer(text):
                t.tag_add(tag, "1.0+%dc" % m.start(), "1.0+%dc" % m.end())

    def _bindings(self):
        c = self.canvas
        c.bind("<ButtonPress-1>", self._c_press)
        c.bind("<B1-Motion>", self._c_drag)
        c.bind("<ButtonRelease-1>", self._c_release)
        c.bind("<Double-Button-1>", self._c_double)
        c.bind("<Button-3>", self._c_menu)
        c.bind("<ButtonPress-2>", lambda e: c.scan_mark(e.x, e.y))
        c.bind("<B2-Motion>", lambda e: c.scan_dragto(e.x, e.y, gain=1))
        c.bind("<Motion>", self._c_motion)
        c.bind("<MouseWheel>", self._c_wheel)
        c.bind("<Button-4>", lambda e: self._c_wheel(e, 120))
        c.bind("<Button-5>", lambda e: self._c_wheel(e, -120))
        r = self.root
        r.bind("<F5>", lambda e: self.reload())
        r.bind("<Control-o>", lambda e: self.open_files())
        r.bind("<Control-q>", lambda e: self.root.destroy())
        r.bind("<Alt-Left>", lambda e: self.go_back())
        r.bind("<Control-plus>", lambda e: self.quick_zoom(1.25))
        r.bind("<Control-equal>", lambda e: self.quick_zoom(1.25))
        r.bind("<Control-minus>", lambda e: self.quick_zoom(1 / 1.25))
        r.bind("<Control-0>", lambda e: self.fit())
        r.bind("<Control-f>", lambda e: (self.left.select(1), self.mod_filter_entry.focus_set()))
        c.bind("<BackSpace>", lambda e: self.go_up())
        c.bind("<plus>", lambda e: self.quick_zoom(1.25))
        c.bind("<equal>", lambda e: self.quick_zoom(1.25))
        c.bind("<KP_Add>", lambda e: self.quick_zoom(1.25))
        c.bind("<minus>", lambda e: self.quick_zoom(1 / 1.25))
        c.bind("<KP_Subtract>", lambda e: self.quick_zoom(1 / 1.25))
        c.bind("<f>", lambda e: self.fit())
        c.bind("<Key-0>", lambda e: self.fit())
        c.bind("<Key-1>", lambda e: self.set_zoom(1.0))
        c.bind("<Enter>", lambda e: c.focus_set())

    def _welcome(self):
        c = self.canvas
        c.delete("all")
        c.create_text(40, 40, anchor="nw", font=self.fonts.get(20, True, False), fill="#1d3f73",
                      text="rtlgraph")
        c.create_text(40, 80, anchor="nw", font=self.fonts.get(14, False, False), fill="#444",
                      text="Open SystemVerilog files, a filelist (.f) or a folder from the File menu.\n\n"
                           "Command line:  python -m rtlgraph -f files.f  [+incdir+dir] [+define+X] [--top name]")

    def _help(self):
        messagebox.showinfo("How to use", (
            "Canvas\n"
            "  click a box: show its ports on the right\n"
            "  double-click a box: go into that instance\n"
            "  click a pin: highlight everything on that net\n"
            "  right-click a box: more actions\n"
            "  mouse wheel or + / -: zoom at the cursor, F or 0: fit, 1: actual size\n"
            "  drag: pan, Ctrl+wheel: scroll up/down, Shift+wheel: scroll sideways\n"
            "  Backspace / Up: go to the parent, Alt+Left: back\n\n"
            "Defines tab\n"
            "  double-click a macro to force it on/off, then the design is re-parsed.\n"
            "  'As in source' removes your override.\n\n"
            "Generate tab\n"
            "  structs, interface, wire<->struct and wire<->interface helpers\n"
            "  for the module shown in the Ports tab."))

    # ------------------------------------------------------------- loading
    def set_status(self, text):
        self.status.config(text=text)

    def load(self, args):
        self.args = list(args)
        src = parse_args(self.args)
        old = self.design
        self.design = Design(src, default_cache_dir() if self.use_cache else None)
        if old is not None:
            self.design.forced = dict(old.forced)
        else:
            self.design.forced = dict(self.initial_forced)
        if not src.files:
            messagebox.showwarning("rtlgraph", "No source files found in:\n" + " ".join(args))
        self.reload()

    def reload(self):
        if self.design is None:
            return
        if self.busy:
            self.set_status("Busy...")
            return
        self.busy = True
        self.progress.configure(value=0, maximum=max(1, len(self.design.src.files)))
        self.set_status("Parsing...")
        d = self.design

        def progress(i, n, path):
            self.q.put(("progress", i, n, path))

        def work():
            try:
                stats = d.build(progress)
                self.q.put(("done", stats))
            except Exception:
                self.q.put(("error", traceback.format_exc()))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        last = None
        try:
            while True:
                msg = self.q.get_nowait()
                if msg[0] == "progress":
                    last = msg
                elif msg[0] == "done":
                    self.busy = False
                    last = None
                    self.progress.configure(value=0)
                    self._built(msg[1])
                elif msg[0] == "error":
                    self.busy = False
                    self.set_status("Parse failed")
                    messagebox.showerror("rtlgraph", msg[1])
        except queue.Empty:
            pass
        if last is not None:
            _, i, n, path = last
            self.progress.configure(maximum=max(1, n), value=i)
            self.set_status("Parsing %d/%d  %s" % (i + 1, n, os.path.basename(path)))
        self.root.after(80, self._poll)

    def _built(self, stats):
        d = self.design
        self.set_status("%d files (%d reused from cache), %d modules/interfaces, %d packages, "
                        "%d warnings%s in %.2fs" % (
                            stats["files"], stats["reused"], stats["units"], stats["packages"],
                            len(d.warnings),
                            (", %d undefined modules" % stats["undefined"]) if stats.get("undefined") else "",
                            stats["seconds"]))
        self.fill_hierarchy()
        self.fill_modules()
        self.fill_defines()
        self.fill_files()
        # keep the current view if it still exists
        if self.path and all(n in d.units for _, n in self.path):
            self.show_path(self.path, remember=False)
            return
        name = None
        if self.want_top and self.want_top in d.units:
            name = self.want_top
        else:
            tops = d.tops()
            if tops:
                name = tops[0].name
            elif d.units:
                name = sorted(d.units)[0]
        if name:
            self.show_path([(name, name)], remember=False)
        else:
            self.canvas.delete("all")

    # ---------------------------------------------------------- left tabs
    def fill_hierarchy(self):
        tv = self.hier
        tv.delete(*tv.get_children())
        self.tree_nodes = {}
        d = self.design
        for u in d.tops():
            iid = u.name
            why = d.top_reasons.get(u.name)
            tv.insert("", "end", iid=iid, text=u.name,
                      values=(u.kind + ("  (not under any top: %s)" % why if why else ""),),
                      open=False, tags=("unres",) if why else ())
            self.tree_nodes[iid] = (u.name, [(u.name, u.name)])
            if u.instances:
                tv.insert(iid, "end", iid=iid + "/__dummy__", text="...")
        roots = tv.get_children()
        if len(roots) == 1:
            tv.item(roots[0], open=True)
            self._hier_populate(roots[0])

    def _hier_open(self, event):
        iid = self.hier.focus()
        self._hier_populate(iid)

    def _hier_populate(self, iid):
        tv = self.hier
        kids = tv.get_children(iid)
        if not (len(kids) == 1 and kids[0].endswith("/__dummy__")):
            return
        tv.delete(kids[0])
        unit_name, path = self.tree_nodes[iid]
        d = self.design
        u = d.units.get(unit_name)
        if u is None:
            return
        gates = {}
        groups = group_instances(u.instances)
        many = len(u.instances) > 2000
        count = 0
        for tname, insts in groups:
            kind = d.inst_kind(insts[0])
            if kind == "gate":
                gates[tname] = len(insts)
                continue
            if many and len(insts) > 20:
                gid = "%s/#%s" % (iid, tname)
                tv.insert(iid, "end", iid=gid, text="%s  \u00d7%d" % (tname, len(insts)),
                          values=(tname,), tags=(self._tag(kind),))
                self.tree_nodes[gid] = (tname, path + [("%s\u00d7%d" % (tname, len(insts)), tname)])
                cu = d.units.get(tname)
                if cu is not None and cu.instances:
                    tv.insert(gid, "end", iid=gid + "/__dummy__", text="...")
                continue
            for inst in insts:
                count += 1
                cid = "%s/%s" % (iid, inst.name)
                if tv.exists(cid):
                    cid += "#%d" % count
                label = inst.name + (inst.array or "")
                tv.insert(iid, "end", iid=cid, text=label, values=(inst.type_name,),
                          tags=(self._tag(kind),))
                self.tree_nodes[cid] = (inst.type_name, path + [(inst.name, inst.type_name)])
                cu = d.units.get(inst.type_name)
                if cu is not None and cu.instances:
                    tv.insert(cid, "end", iid=cid + "/__dummy__", text="...")
        if gates:
            txt = ", ".join("%s\u00d7%d" % (g, n) for g, n in sorted(gates.items()))
            tv.insert(iid, "end", iid=iid + "/__gates__", text="gates: " + txt, tags=("gate",))

    def _tag(self, kind):
        return {"interface": "iface", "unresolved": "unres", "gate": "gate"}.get(kind, "")

    def _hier_select(self, event):
        sel = self.hier.selection()
        if not sel or sel[0] not in self.tree_nodes or self.busy:
            return
        name, path = self.tree_nodes[sel[0]]
        if name in self.design.units:
            self.show_path(path)

    def fill_modules(self):
        if self.design is None:
            return
        tv = self.mods
        tv.delete(*tv.get_children())
        flt = self.mod_filter.get().strip().lower()
        d = self.design
        rows = []
        for u in list(d.units.values()) + list(d.packages.values()):
            if flt and flt not in u.name.lower():
                continue
            rows.append(u)
        rows.sort(key=lambda u: u.name.lower())
        for u in rows[:5000]:
            tv.insert("", "end", iid="m:" + u.name, text=u.name,
                      values=(u.kind, os.path.basename(u.file)))
        if len(rows) > 5000:
            tv.insert("", "end", text="... %d more, refine the filter" % (len(rows) - 5000))

    def _mods_open(self, event=None):
        sel = self.mods.selection()
        if not sel or not sel[0].startswith("m:"):
            return
        name = sel[0][2:]
        if name in self.design.units:
            self.show_path([(name, name)])
        else:
            self.show_source(self.design.packages[name].file, self.design.packages[name].line)

    def _mods_select(self, event=None):
        sel = self.mods.selection()
        if not sel or not sel[0].startswith("m:"):
            return
        name = sel[0][2:]
        u = self.design.unit(name)
        if u is not None:
            self.focus_unit(u)

    def fill_defines(self):
        if self.design is None:
            return
        tv = self.defs
        keep = tv.selection()
        tv.delete(*tv.get_children())
        flt = self.def_filter.get().strip().lower()
        for r in self.design.defines_table():
            if r["guard"] and not self.show_guards.get() and not r["forced"]:
                continue
            if flt and flt not in r["name"].lower():
                continue
            state = r["state"]
            if r["forced"]:
                state = "forced " + ("on" if self.design.forced[r["name"]] is not None else "off")
            elif r["cmdline"]:
                state += " (cmd)"
            val = r["value"]
            if r["params"] is not None:
                val = "(%s) %s" % (",".join(p[0] for p in r["params"]), val)
            tags = []
            if r["forced"]:
                tags.append("forced")
            if r["state"] != "defined":
                tags.append("off")
            tv.insert("", "end", iid="d:" + r["name"], text=r["name"],
                      values=(state, val.replace("\n", " ")[:80], len(r["tested"])), tags=tags)
        for k in keep:
            if tv.exists(k):
                tv.selection_set(k)
                tv.see(k)

    def _defs_select(self, event=None):
        sel = self.defs.selection()
        if not sel:
            return
        name = sel[0][2:]
        d = self.design
        m = d.final_macros.get(name)
        if name in d.forced and d.forced[name] is not None:
            self.def_value.set(d.forced[name])
        elif m is not None and m.params is None:
            self.def_value.set(m.body)
        else:
            self.def_value.set("")
        rows = [r for r in d.defines_table() if r["name"] == name]
        if rows:
            r = rows[0]
            locs = r["defined"][:1] or r["tested"][:1]
            if locs:
                self.show_source(locs[0][0], locs[0][1])

    def toggle_define(self):
        sel = self.defs.selection()
        if not sel or self.design is None:
            return
        name = sel[0][2:]
        d = self.design
        if name in d.forced:
            now_on = d.forced[name] is not None
            mode = "undef" if now_on else "def"
        else:
            mode = "undef" if name in d.final_macros else "def"
        self.set_define(mode)

    def set_define(self, mode, name=None):
        if self.design is None:
            return
        if name is None:
            sel = self.defs.selection()
            if not sel:
                return
            name = sel[0][2:]
        d = self.design
        if mode == "clear":
            d.forced.pop(name, None)
        elif mode == "undef":
            d.forced[name] = None
        else:
            d.forced[name] = self.def_value.get()
        self.fill_defines()
        if self.auto_apply.get():
            self.reload()
        else:
            self.set_status("Override set for `%s; press Apply to re-parse" % name)

    def new_define(self):
        win = tk.Toplevel(self.root)
        win.title("New macro")
        win.transient(self.root)
        ttk.Label(win, text="Name").grid(row=0, column=0, padx=6, pady=6, sticky="w")
        nv = tk.StringVar()
        ttk.Entry(win, textvariable=nv, width=28).grid(row=0, column=1, padx=6, pady=6)
        ttk.Label(win, text="Value").grid(row=1, column=0, padx=6, sticky="w")
        vv = tk.StringVar()
        ttk.Entry(win, textvariable=vv, width=28).grid(row=1, column=1, padx=6)

        def ok():
            n = nv.get().strip().lstrip("`")
            if n:
                self.def_value.set(vv.get())
                self.design.forced[n] = vv.get()
                self.fill_defines()
                if self.auto_apply.get():
                    self.reload()
            win.destroy()
        ttk.Button(win, text="Define", command=ok).grid(row=2, column=1, sticky="e", padx=6, pady=6)

    def fill_files(self):
        d = self.design
        tv = self.files
        tv.delete(*tv.get_children())
        for e in d.entries:
            tv.insert("", "end", iid="f:" + e.path, text=os.path.basename(e.path),
                      values=(", ".join(u.name for u in e.units)[:60], "%.0f" % (e.seconds * 1000)))
        skipped = list(d.src.skipped)
        if skipped or d.skipped_units:
            node = tv.insert("", "end", iid="skipped", text="not read (skip list): %d" % (
                len(skipped) + len(d.skipped_units)), values=("", ""), tags=("unres",))
            for k, f in enumerate(skipped[:2000]):
                tv.insert(node, "end", iid="s%d" % k, text=short_path(f), values=("", ""))
            for k, u in enumerate(d.skipped_units[:2000]):
                tv.insert(node, "end", iid="su%d" % k, text="module " + u.name,
                          values=(short_path(u.file), ""))
        tv.tag_configure("unres", foreground="#888888")
        wv = self.warns
        wv.delete(*wv.get_children())
        for i, (f, line, msg) in enumerate(d.warnings[:3000]):
            where = (("%s:%d" % (os.path.basename(f), line)) if line else os.path.basename(f)) if f else "-"
            wv.insert("", "end", iid="w%d" % i, text=where, values=(msg,))
        self.warn_list = d.warnings
        self.left.tab(3, text="Files (%d \u26a0)" % len(d.warnings) if d.warnings else "Files")

    def _files_open(self, event=None):
        sel = self.files.selection()
        if sel and sel[0].startswith("f:"):
            self.show_source(sel[0][2:], 1)

    def _warn_open(self, event=None):
        sel = self.warns.selection()
        if sel:
            f, line, _ = self.warn_list[int(sel[0][1:])]
            if f:
                self.show_source(f, line)

    # --------------------------------------------------------- navigation
    def show_path(self, path, remember=True):
        if remember and self.path and path != self.path:
            self.history.append(list(self.path))
            del self.history[:-100]
        self.path = list(path)
        self.hl_key = None       # a new module: box indices mean something else now
        self._crumbs()
        self.redraw(fit_if_new=True)
        u = self.design.units.get(self.path[-1][1])
        if u is not None:
            self.focus_unit(u)

    def _crumbs(self):
        for w in self.crumbs.winfo_children():
            w.destroy()
        for i, (label, name) in enumerate(self.path):
            if i:
                ttk.Label(self.crumbs, text="\u203a").pack(side="left")
            text = label if label == name else "%s (%s)" % (label, name)
            b = ttk.Button(self.crumbs, text=text, style="Crumb.TButton",
                           command=lambda k=i: self.show_path(self.path[:k + 1]))
            b.pack(side="left", padx=1)

    def go_up(self):
        if len(self.path) > 1:
            self.show_path(self.path[:-1])
        elif self.path and self.design is not None:
            # go to a parent module of the current one, if any
            parents = sorted(self.design.parents.get(self.path[-1][1], ()))
            if parents:
                self.show_path([(parents[0], parents[0])])

    def go_back(self):
        if self.history:
            p = self.history.pop()
            self.show_path(p, remember=False)

    def descend(self, box):
        if box.group:
            name = box.inst.type_name
            self.show_path(self.path + [("%s\u00d7%d" % (name, len(box.group)), name)])
            return
        if box.unit is None or box.unit.kind == "udp":
            self.focus_box(box)
            return
        self.show_path(self.path + [(box.inst.name, box.inst.type_name)])

    # ------------------------------------------------------------- canvas
    def current_unit(self):
        if not self.path or self.design is None:
            return None
        return self.design.units.get(self.path[-1][1])

    def _layout_boxes(self, u, env):
        d = self.design
        fnt = self.fonts.get(12)
        cw = fnt.measure("0")
        self.cw = cw
        boxes = []
        insts = u.instances
        grouped = self.group_mode.get() and len(insts) > GROUP_THRESHOLD
        label_on = self.show_labels.get() and not grouped
        if grouped:
            groups = sorted(group_instances(insts), key=lambda g: (-len(g[1]), g[0]))
            for i, (tname, members) in enumerate(groups):
                b = Box()
                b.idx = i
                b.inst = members[0]
                b.group = members
                b.kind = d.inst_kind(members[0])
                b.unit = d.units.get(tname)
                b.pins = []
                b.left, b.right = [], []
                b.title = "%s \u00d7%d" % (tname, len(members))
                b.sub = b.kind
                b.w = max(150, cw * len(b.title) + 30)
                b.h = 52
                b.lw = b.rw = 0
                b.logic = None
                b.py0 = 50
                boxes.append(b)
            return boxes, False
        for i, inst in enumerate(insts):
            child, kind, pins = instance_pins(d, inst, env)
            b = Box()
            b.idx = i
            b.inst = inst
            b.group = None
            b.unit = child
            b.kind = kind
            b.pins = pins
            b.left = [p for p in pins if p.side() in ("left", "top")]
            b.right = [p for p in pins if p.side() in ("right", "bottom")]
            b.title = inst.name + (inst.array or "")
            b.sub = inst.type_name + ("" if kind in ("module",) else "  [%s]" % kind)
            b.logic = None
            b.py0 = 50
            nl = min(len(b.left), MAX_PINS_SIDE)
            nr = min(len(b.right), MAX_PINS_SIDE)
            ml = max([len(p.name) for p in b.left[:MAX_PINS_SIDE]] + [0])
            mr = max([len(p.name) for p in b.right[:MAX_PINS_SIDE]] + [0])
            b.w = max(130, cw * (ml + mr) + 50, cw * len(b.title) + 24, cw * len(b.sub) + 24)
            b.h = 44 + max(nl + (len(b.left) > MAX_PINS_SIDE), nr + (len(b.right) > MAX_PINS_SIDE), 1) * 18
            if label_on:
                b.lw = cw * max([len(self._lab(p)) for p in b.left[:MAX_PINS_SIDE]] + [0]) + 8
                b.rw = cw * max([len(self._lab(p)) for p in b.right[:MAX_PINS_SIDE]] + [0]) + 8
            else:
                b.lw = b.rw = 0
            boxes.append(b)
        if self.show_logic.get() and u.logic:
            boxes.extend(self._logic_boxes(u, env, boxes, cw))
        return boxes, label_on

    # ---- internal logic as clouds / pass-throughs
    def _logic_elements(self, u):
        """Merge logic with identical connections; merge per kind if there are many."""
        merged = {}
        order = []
        for lg in u.logic:
            key = (lg.kind, lg.reads, lg.writes, lg.gen, lg.cond)
            if key in merged:
                merged[key].append(lg)
            else:
                merged[key] = [lg]
                order.append(key)
        elems = [merged[k] for k in order]
        if len(elems) <= LOGIC_MERGE:
            return elems
        buckets = {}
        for group in elems:
            k = {"pass": "pass", "const": "pass", "ff": "ff"}.get(group[0].kind, "comb")
            buckets.setdefault(k, []).extend(group)
        return [buckets[k] for k in ("comb", "ff", "pass") if k in buckets]

    def _logic_boxes(self, u, env, inst_boxes, cw):
        d = self.design
        skip = set(env)
        for t in list(u.typedefs) + [t for imp in u.imports for t in
                                     (d.packages[imp].typedefs if imp in d.packages else [])]:
            if t.kind == "enum":
                for it in t.items:
                    skip.add(it.split("=")[0].strip())
        elems = self._logic_elements(u)
        # widths of nets we can tell: parent ports and pins wired straight to a net
        width = {}
        for p in unit_pins(d, u, env):
            if p.width is not None:
                width[p.name] = p.width
        for b in inst_boxes:
            for p in b.pins:
                if p.width is not None and p.expr and p.expr.strip() in p.nets:
                    width.setdefault(p.expr.strip(), p.width)
        count = {}
        for p in u.ports:
            count[p.name] = count.get(p.name, 0) + 1
        for b in inst_boxes:
            for n in set(n for p in b.pins for n in p.nets):
                count[n] = count.get(n, 0) + 1
        for group in elems:
            for n in set(n for lg in group for n in lg.reads + lg.writes):
                count[n] = count.get(n, 0) + 1
        out = []
        idx = len(inst_boxes)
        for group in elems:
            lg0 = group[0]
            reads = []
            writes = []
            clocks = set()
            for lg in group:
                reads.extend(x for x in lg.reads if x not in reads)
                writes.extend(x for x in lg.writes if x not in writes)
                clocks.update(lg.clocks)
            ins = [n for n in reads if n not in skip and n not in writes and count.get(n, 0) >= 2]
            outs = [n for n in writes if n not in skip and (count.get(n, 0) >= 2 or n not in reads)]
            if not ins and not outs:
                continue
            kinds = set(lg.kind for lg in group)
            if kinds == {"pass"} and any(n in ins for lg in group for n in lg.sel):
                kinds = {"assign"}   # a[i] with a signal index: that's a mux, not a wire
            kind = next(iter(kinds)) if len(kinds) == 1 else ("comb" if "ff" not in kinds else "ff")
            if kinds <= {"pass", "const"} and len(kinds) == 2:
                kind = "pass"
            b = Box()
            b.idx = idx
            idx += 1
            b.group = None
            b.unit = None
            b.kind = "logic_" + kind
            b.logic = group
            b.inst = Instance(kind, lg0.label, gen=lg0.gen, file=lg0.file, line=lg0.line,
                              cond=lg0.cond)
            pins = []
            for n in ins:
                p = Pin(n, "input", "", width.get(n), n)
                p.clock = n in clocks
                pins.append(p)
            for n in outs:
                pins.append(Pin(n, "output", "", width.get(n), n))
            b.pins = pins
            b.left = [p for p in pins if p.direction == "input"]
            b.right = [p for p in pins if p.direction == "output"]
            many = len(group) > 1
            if kind in ("pass", "const"):
                if kind == "const" and not many:
                    b.title = "tie " + lg0.text.split("=", 1)[-1].strip()[:16]
                else:
                    b.title = "pass" + (" \u00d7%d" % len(group) if many else "")
                b.py0 = 30
            else:
                name = {"ff": "always_ff", "comb": "always_comb", "latch": "always_latch",
                        "assign": "assign"}[kind]
                if lg0.label not in ("assign", "always", "always_ff", "always_comb",
                                     "always_latch") and not many:
                    name = lg0.label
                if many:
                    name = {"ff": "registers", "pass": "pass-throughs"}.get(kind, "logic")
                    name += " \u00d7%d" % len(group)
                b.title = name
                b.py0 = 42
            b.sub = ""
            nl = min(len(b.left), MAX_PINS_SIDE)
            nr = min(len(b.right), MAX_PINS_SIDE)
            ml = max([len(p.name) for p in b.left[:MAX_PINS_SIDE]] + [0])
            mr = max([len(p.name) for p in b.right[:MAX_PINS_SIDE]] + [0])
            b.w = max(70 if kind in ("pass", "const") else 110, cw * (ml + mr) + 40,
                      cw * len(b.title) + 30)
            b.h = b.py0 + max(nl + (len(b.left) > MAX_PINS_SIDE),
                              nr + (len(b.right) > MAX_PINS_SIDE), 1) * 18 - 4
            b.lw = b.rw = 0
            out.append(b)
        return out

    def _draw_logic_shape(self, b, fill, line, tags):
        """Cloud for logic (scalloped top and bottom), rounded pill for pass/tie."""
        c = self.canvas
        z = self.zoom
        x0, y0, x1, y1 = b.x, b.y, b.x + b.w, b.y + b.h
        if b.kind in ("logic_pass", "logic_const"):
            r = min(10, (y1 - y0) / 2.0)
            pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r, x1, y1 - r, x1, y1, x1 - r, y1,
                   x0 + r, y1, x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
            return c.create_polygon(*[v * z for v in pts], smooth=True, fill=fill, outline=line,
                                    width=max(1, 1.4 * z), dash=(5, 3), tags=tags)
        bump = 9.0
        n = max(2, int((x1 - x0) / 26))
        step = (x1 - x0) / n
        pts = [x0, y0 + bump, x0, y0 + bump]
        for k in range(n):
            pts += [x0 + step * (k + 0.5), y0 - bump * 0.4, x0 + step * (k + 1), y0 + bump]
        pts += [x1, y0 + bump, x1, y1 - bump, x1, y1 - bump]
        for k in range(n):
            pts += [x1 - step * (k + 0.5), y1 + bump * 0.4, x1 - step * (k + 1), y1 - bump]
        pts += [x0, y1 - bump, x0, y0 + bump]
        return c.create_polygon(*[v * z for v in pts], smooth=True, fill=fill, outline=line,
                                width=max(1, 1.6 * z), tags=tags)

    def _lab(self, pin):
        e = pin.expr
        if e is None:
            return "(open)" if pin.direction != "?" else ""
        if e == "":
            return "(open)"
        return e if len(e) <= 28 else e[:26] + ".."

    def redraw(self, fit_if_new=False):
        c = self.canvas
        c.delete("all")
        self._T = (0.0, 0.0)
        self._update_zoom_label()
        self.pin_items = {}
        self.box_items = {}
        self.hl_items = []
        self.tip_items = []
        u = self.current_unit()
        if u is None:
            return
        d = self.design
        t0 = time.time()
        env = d.param_env(u)
        parent_pins = unit_pins(d, u, env)
        boxes, label_on = self._layout_boxes(u, env)
        self.boxes = boxes
        z = self.zoom
        cw = self.cw
        # ---- place children in a grid; spacing follows the largest box per row/column
        n = len(boxes)
        if n:
            avg_w = sum(b.w + b.lw + b.rw for b in boxes) / float(n)
            avg_h = sum(b.h for b in boxes) / float(n)
            cols = max(1, int(round(math.sqrt(n * avg_h * 1.6 / max(avg_w, 1.0)))))
            cols = min(cols, n)
        else:
            cols = 1
        rows = int(math.ceil(n / float(cols))) if n else 0
        colw = [0] * cols
        rowh = [0] * max(rows, 1)
        for k, b in enumerate(boxes):
            colw[k % cols] = max(colw[k % cols], b.w + b.lw + b.rw)
            rowh[k // cols] = max(rowh[k // cols], b.h)
        GX, GY = 72, 56   # gaps double as wiring channels
        pin_l = [p for p in parent_pins if p.side() in ("left", "top")]
        pin_r = [p for p in parent_pins if p.side() in ("right", "bottom")]
        lab_l = cw * max([len(p.name) + len(p.width_label()) + 1 for p in pin_l] + [4]) + 40
        fx = lab_l + 30
        fy = 30
        inner_x = fx + 60
        inner_y = fy + 40 + GY / 2.0
        xs = []
        x = inner_x
        for w in colw:
            xs.append(x)
            x += w + GX
        ys = []
        y = inner_y
        for h in rowh:
            ys.append(y)
            y += h + GY
        inner_w = (x - GX - inner_x) if n else 300
        inner_h = (y - GY - inner_y) if n else 60
        fw = max(inner_w + 120, cw * len(u.name) + 80, 360)
        need_h = max(len(pin_l), len(pin_r)) * 22 + 70
        fh = max(inner_h + 100, need_h)
        for k, b in enumerate(boxes):
            col = k % cols
            b.x = xs[col] + b.lw + (colw[col] - (b.w + b.lw + b.rw)) / 2.0
            b.y = ys[k // cols]
            b.col = col
            b.row = k // cols
        self.lay = {"xs": xs, "colw": colw, "ys": ys, "rowh": rowh, "GX": GX, "GY": GY,
                    "fx": fx, "fy": fy, "fw": fw, "fh": fh, "n": n}

        # ---- parent frame
        S = lambda v: v * z
        kind_fill, kind_line, kind_title = KIND_STYLE.get(u.kind, KIND_STYLE["module"])
        c.create_rectangle(S(fx), S(fy), S(fx + fw), S(fy + fh), outline=kind_line,
                           width=max(1, 2.5 * z), fill=PARENT_FILL, tags=("frame",))
        c.create_text(S(fx + 12), S(fy + 10), anchor="nw", text=u.name,
                      font=self.fonts.get(17 * z, True, False), fill=kind_title, tags=("frame",))
        small = 12 * z >= 6
        fnt = self.fonts.get(12 * z)
        fnt_s = self.fonts.get(10.5 * z)
        positions = {}
        step_l = (fh - 70) / float(max(len(pin_l), 1))
        step_l = min(step_l, 26)
        for i, p in enumerate(pin_l):
            py = fy + 50 + i * step_l
            self._draw_pin(-1, p, fx, py, "left", outer=True, font=fnt, small=small)
            positions.setdefault(p.name, []).append((fx, py))
        step_r = min((fh - 70) / float(max(len(pin_r), 1)), 26)
        for i, p in enumerate(pin_r):
            py = fy + 50 + i * step_r
            self._draw_pin(-1, p, fx + fw, py, "right", outer=True, font=fnt, small=small)

        # ---- children
        fnt_t = self.fonts.get(13 * z, True)
        fnt_k = self.fonts.get(11 * z)
        for b in boxes:
            fill, line, tcol = KIND_STYLE.get(b.kind, KIND_STYLE["module"])
            if b.group:
                fill, line, tcol = KIND_STYLE["group"]
            dash = (4, 3) if b.kind in ("unresolved", "skipped") else None
            cond = b.inst.cond
            tags = ("box", "b%d" % b.idx)
            if b.logic is not None:
                r = self._draw_logic_shape(b, fill, line, tags)
                small_kind = b.kind in ("logic_pass", "logic_const")
                t1 = c.create_text(S(b.x + b.w / 2.0), S(b.y + (5 if small_kind else 8)), anchor="n",
                                   text=b.title, font=fnt_k if small_kind else fnt_t, fill=tcol, tags=tags)
                self.box_items[r] = b.idx
                self.box_items[t1] = b.idx
            else:
                r = c.create_rectangle(S(b.x), S(b.y), S(b.x + b.w), S(b.y + b.h), fill=fill,
                                       outline=line, width=max(1, 1.6 * z), dash=dash, tags=tags)
                self.box_items[r] = b.idx
                t1 = c.create_text(S(b.x + 8), S(b.y + 5), anchor="nw", text=b.title, font=fnt_t,
                                   fill=tcol, tags=tags)
                t2 = c.create_text(S(b.x + 8), S(b.y + 22), anchor="nw", text=b.sub, font=fnt_k,
                                   fill="#555", tags=tags)
                self.box_items[t1] = b.idx
                self.box_items[t2] = b.idx
            if cond or b.inst.gen:
                note = " ".join(x for x in (("gen " + b.inst.gen) if b.inst.gen else "",
                                            ("`" + cond) if cond else "") if x)
                c.create_text(S(b.x + b.w), S(b.y - 2), anchor="se", text=note, font=fnt_s,
                              fill="#b45309")
            if b.group:
                continue
            for side, plist, px in (("left", b.left, b.x), ("right", b.right, b.x + b.w)):
                for i, p in enumerate(plist[:MAX_PINS_SIDE]):
                    py = b.y + b.py0 + i * 18
                    self._draw_pin(b.idx, p, px, py, side, outer=False, font=fnt, small=small,
                                   label=label_on and b.logic is None, font_s=fnt_s)
                    if p.clock and side == "left":
                        # flop-style clock wedge
                        c.create_line(S(px), S(py - 5), S(px + 7), S(py), S(px), S(py + 5),
                                      fill=line, width=max(1, 1.3 * z))
                if len(plist) > MAX_PINS_SIDE:
                    py = b.y + b.py0 + MAX_PINS_SIDE * 18
                    c.create_text(S(px + (8 if side == "left" else -8)), S(py), anchor="w" if side == "left" else "e",
                                  text="+%d more" % (len(plist) - MAX_PINS_SIDE), font=fnt_s, fill="#777")
        if self.show_wires.get() and not any(b.group for b in boxes):
            self._draw_wires()
        self._scrollregion()
        if fit_if_new:
            self.root.after(120, self._fit_if_needed)
        self.draw_seconds = time.time() - t0
        if self.hl_key is not None:
            self._restore_highlight()

    def _draw_pin(self, idx, p, x, y, side, outer, font, small, label=False, font_s=None):
        c = self.canvas
        z = self.zoom
        col = DIR_COLOUR.get(p.direction, "#777")
        L = 16
        if side == "left":
            x0, x1 = x - L, x
        else:
            x0, x1 = x, x + L
        width = 1.2 * z
        wl = p.width_label()
        if p.is_interface:
            width = 3 * z
        elif wl and wl not in ("", "1"):
            width = 2.4 * z
        tag = ("pin",)
        ln = c.create_line(x0 * z, y * z, x1 * z, y * z, fill=col, width=max(1, width),
                           capstyle="butt", tags=tag)
        dot = c.create_oval((x0 if side == "left" else x1) * z - 3 * z, y * z - 3 * z,
                            (x0 if side == "left" else x1) * z + 3 * z, y * z + 3 * z,
                            fill=col, outline=col, tags=tag)
        items = [ln, dot]
        if small:
            if outer:
                # parent port: label outside the frame
                txt = p.name + ((" [%s]" % wl) if wl and not p.is_interface else "")
                if p.is_interface:
                    txt = "%s : %s" % (p.name, p.type_text)
                if side == "left":
                    t = c.create_text((x0 - 6) * z, y * z, anchor="e", text=txt, font=font, fill=col, tags=tag)
                else:
                    t = c.create_text((x1 + 6) * z, y * z, anchor="w", text=txt, font=font, fill=col, tags=tag)
                items.append(t)
                if p.cond:
                    tw = font.measure(txt) / z + 8
                    cx = (x0 - 6 - tw) if side == "left" else (x1 + 6 + tw)
                    t2 = c.create_text(cx * z, y * z, anchor="e" if side == "left" else "w",
                                       text="`" + p.cond, font=self.fonts.get(10.5 * z), fill="#b45309")
                    items.append(t2)
            else:
                if side == "left":
                    t = c.create_text((x + (11 if p.clock else 5)) * z, y * z, anchor="w", text=p.name,
                                      font=font, fill=col, tags=tag)
                else:
                    t = c.create_text((x - 5) * z, y * z, anchor="e", text=p.name, font=font, fill=col, tags=tag)
                items.append(t)
                if label:
                    lab = self._lab(p)
                    if lab:
                        lc = "#9ca3af" if lab == "(open)" else "#374151"
                        if side == "left":
                            t3 = c.create_text((x0 - 4) * z, (y - 1) * z, anchor="se", text=lab,
                                               font=font_s, fill=lc, tags=tag)
                        else:
                            t3 = c.create_text((x1 + 4) * z, (y - 1) * z, anchor="sw", text=lab,
                                               font=font_s, fill=lc, tags=tag)
                        items.append(t3)
        end_x = x0 if side == "left" else x1
        for it in items:
            self.pin_items[it] = (idx, p, end_x, y, side)

    def _endpoints(self):
        """net name -> list of (x, y, side, is_driver)"""
        nets = {}
        seen = set()
        for it, (idx, p, x, y, side) in self.pin_items.items():
            key = (idx, p.name, side)
            if key in seen:
                continue
            seen.add(key)
            names = p.nets if idx >= 0 else frozenset((p.name,))
            drv = (idx < 0 and p.direction == "input") or (idx >= 0 and p.direction == "output")
            for nname in names:
                nets.setdefault(nname, []).append((x, y, side, drv, idx))
        return nets

    def _draw_wires(self):
        c = self.canvas
        z = self.zoom
        palette = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#db2777", "#0891b2",
                   "#4d7c0f", "#9333ea", "#ea580c"]
        nets = self._endpoints()
        k = 0
        for name, eps in sorted(nets.items()):
            if len(eps) < 2 or len(eps) > 14:
                continue
            col = palette[k % len(palette)]
            track = (k % 7) - 3      # spread nets over parallel tracks in each channel
            k += 1
            drv = [e for e in eps if e[3]] or eps[:1]
            src = drv[0]
            for e in eps:
                if e is src:
                    continue
                self._route(src, e, col, width=max(1, 1.1 * z), tags=("wire",), track=track)
        c.tag_lower("wire")
        c.tag_raise("wire", "frame")

    def _channel_x(self, ep):
        """x of the vertical gap (channel) next to a pin end point."""
        lay = self.lay
        xs, colw, GX = lay["xs"], lay["colw"], lay["GX"]
        x, y, side, drv, idx = ep
        if not xs or not lay["n"]:
            return lay["fx"] + lay["fw"] / 2.0
        if idx < 0:
            col = 0 if side == "left" else len(xs) - 1
            # parent ports face inwards
            return xs[0] - GX / 2.0 if side == "left" else xs[col] + colw[col] + GX / 2.0
        col = self.boxes[idx].col
        if side == "left":
            return xs[col] - GX / 2.0
        return xs[col] + colw[col] + GX / 2.0

    def _row_gaps(self):
        lay = self.lay
        ys, rowh, GY = lay["ys"], lay["rowh"], lay["GY"]
        if not lay["n"]:
            return [lay["fy"] + lay["fh"] - 20]
        gaps = [ys[0] - GY / 2.0]
        for r in range(len(ys)):
            gaps.append(ys[r] + rowh[r] + GY / 2.0)
        return gaps

    def _route(self, a, b, col, width, tags, track=0):
        """Orthogonal route that stays in the gaps between boxes: out of the pin to the
        column gap beside it, along that gap to a row gap, across, and back in."""
        c = self.canvas
        z = self.zoom
        off = track * 5.0
        x1, y1 = a[0], a[1]
        x2, y2 = b[0], b[1]
        cx1 = self._channel_x(a) + off
        cx2 = self._channel_x(b) + off
        if abs(cx1 - cx2) < 1:
            pts = [x1, y1, cx1, y1, cx1, y2, x2, y2]
        else:
            gaps = self._row_gaps()
            hy = min(gaps, key=lambda g: (abs(y1 - g) + abs(y2 - g), abs(y1 - g))) + off * 0.6
            pts = [x1, y1, cx1, y1, cx1, hy, cx2, hy, cx2, y2, x2, y2]
        return c.create_line(*[v * z for v in pts], fill=col, width=width, tags=tags,
                             joinstyle="miter")

    def _scrollregion(self):
        c = self.canvas
        bb = c.bbox("all")
        if bb:
            c.configure(scrollregion=(bb[0] - 60, bb[1] - 60, bb[2] + 60, bb[3] + 60))

    def _fit_if_needed(self):
        self.root.update_idletasks()
        self.fit(max_zoom=1.3)

    def fit(self, max_zoom=1.6):
        c = self.canvas
        if self._zoom_job is not None:
            self.root.after_cancel(self._zoom_job)
            self._zoom_job = None
            self.redraw()
        for _ in range(2):
            bb = c.bbox("all")
            if not bb:
                return
            cw_, ch_ = max(c.winfo_width(), 100), max(c.winfo_height(), 100)
            w = (bb[2] - bb[0] + 60) / self.zoom
            h = (bb[3] - bb[1] + 60) / self.zoom
            z = min(cw_ / w, ch_ / h)
            z = max(0.05, min(z, max_zoom))
            if abs(z - self.zoom) < 0.01:
                break
            self.zoom = z
            self.redraw()
        bb = c.bbox("all")
        if bb:
            # centre the drawing in the view
            cw_, ch_ = c.winfo_width(), c.winfo_height()
            pad_x = max(0, (cw_ - (bb[2] - bb[0])) / 2.0)
            pad_y = max(0, (ch_ - (bb[3] - bb[1])) / 2.0)
            c.configure(scrollregion=(bb[0] - pad_x, bb[1] - pad_y, bb[2] + pad_x, bb[3] + pad_y))
        c.xview_moveto(0)
        c.yview_moveto(0)

    def set_zoom(self, z, anchor=None):
        z = max(0.03, min(z, 6.0))
        c = self.canvas
        if self._zoom_job is not None:
            self.root.after_cancel(self._zoom_job)
            self._zoom_job = None
        if anchor is None:
            anchor = (c.winfo_width() / 2, c.winfo_height() / 2)
        mx, my = self._model_at(anchor[0], anchor[1])
        self.zoom = z
        self.redraw()
        sr = [float(v) for v in str(c.cget("scrollregion")).split()] or [0, 0, 1, 1]
        if len(sr) == 4:
            w = sr[2] - sr[0]
            h = sr[3] - sr[1]
            c.xview_moveto((mx * z - anchor[0] - sr[0]) / max(w, 1))
            c.yview_moveto((my * z - anchor[1] - sr[1]) / max(h, 1))

    # ---- canvas events
    def _hit(self, event):
        c = self.canvas
        x, y = c.canvasx(event.x), c.canvasy(event.y)
        items = c.find_overlapping(x - 2, y - 2, x + 2, y + 2)
        pin = None
        box = None
        for it in reversed(items):
            if it in self.pin_items and pin is None:
                pin = self.pin_items[it]
            if it in self.box_items and box is None:
                box = self.box_items[it]
        return pin, box

    def _c_press(self, event):
        self._settle_zoom()
        self.canvas.focus_set()
        self._drag = (event.x, event.y, False)
        self.canvas.scan_mark(event.x, event.y)

    def _c_drag(self, event):
        if self._drag is None:
            return
        x0, y0, moved = self._drag
        if moved or abs(event.x - x0) + abs(event.y - y0) > 4:
            self._drag = (x0, y0, True)
            self.canvas.scan_dragto(event.x, event.y, gain=1)

    def _c_release(self, event):
        if self._drag is None:
            return
        moved = self._drag[2]
        self._drag = None
        if moved:
            return
        pin, box = self._hit(event)
        if pin is not None:
            self.highlight_net(pin)
            if pin[0] >= 0:
                self.focus_box(self.boxes[pin[0]], select_port=pin[1].name)
            return
        self.clear_highlight()
        if box is not None:
            self.focus_box(self.boxes[box])
        else:
            u = self.current_unit()
            if u is not None:
                self.focus_unit(u)

    def _c_double(self, event):
        self._settle_zoom()
        pin, box = self._hit(event)
        if box is not None:
            self.descend(self.boxes[box])

    def _c_menu(self, event):
        pin, box = self._hit(event)
        m = tk.Menu(self.root, tearoff=0)
        if box is not None:
            b = self.boxes[box]
            self.focus_box(b)
            m.add_command(label="Go into %s" % b.inst.type_name, command=lambda: self.descend(b))
            m.add_command(label="Show instance source", command=lambda: self.show_source(b.inst.file, b.inst.line))
            if b.unit is not None:
                m.add_command(label="Show module source", command=lambda: self.show_source(b.unit.file, b.unit.line))
                m.add_command(label="Open %s as top" % b.unit.name,
                              command=lambda: self.show_path([(b.unit.name, b.unit.name)]))
                m.add_command(label="Generate for %s..." % b.unit.name,
                              command=lambda: (self.focus_unit(b.unit), self.right.select(3)))
        else:
            m.add_command(label="Up one level", command=self.go_up)
            m.add_command(label="Fit", command=self.fit)
            u = self.current_unit()
            if u is not None:
                m.add_command(label="Generate for %s..." % u.name,
                              command=lambda: (self.focus_unit(u), self.right.select(3)))
        m.tk_popup(event.x_root, event.y_root)

    def _c_wheel(self, event, delta=None):
        d = delta if delta is not None else event.delta
        if d == 0:
            return
        steps = -1 if d > 0 else 1
        if event.state & 0x0001:  # Shift -> scroll sideways
            self.canvas.xview_scroll(steps * 3, "units")
            return
        if event.state & 0x0004:  # Ctrl -> scroll up/down
            self.canvas.yview_scroll(steps * 3, "units")
            return
        self.quick_zoom(1.2 if d > 0 else 1 / 1.2, (event.x, event.y))

    def quick_zoom(self, f, anchor=None):
        """Scale what is on screen at once (fast even for big views); the sharp
        redraw with properly sized text happens when the wheel stops."""
        c = self.canvas
        newz = max(0.03, min(self.zoom * f, 6.0))
        f = newz / self.zoom
        if abs(f - 1) < 1e-3:
            return
        if anchor is None:
            anchor = (c.winfo_width() / 2.0, c.winfo_height() / 2.0)
        cx, cy = c.canvasx(anchor[0]), c.canvasy(anchor[1])
        c.scale("all", cx, cy, f, f)
        tx, ty = self._T
        self._T = (cx + (tx - cx) * f, cy + (ty - cy) * f)
        self.zoom = newz
        self._zoom_anchor = anchor
        self._update_zoom_label()
        if self._zoom_job is not None:
            self.root.after_cancel(self._zoom_job)
        self._zoom_job = self.root.after(220, self._settle_zoom)

    def _settle_zoom(self):
        if self._zoom_job is not None:
            self.root.after_cancel(self._zoom_job)
            self._zoom_job = None
            self.set_zoom(self.zoom, self._zoom_anchor)

    def _model_at(self, sx, sy):
        c = self.canvas
        tx, ty = self._T
        return (c.canvasx(sx) - tx) / self.zoom, (c.canvasy(sy) - ty) / self.zoom

    def _update_zoom_label(self):
        if hasattr(self, "zoom_label"):
            self.zoom_label.config(text="%d%%" % round(self.zoom * 100))

    def _c_motion(self, event):
        c = self.canvas
        for it in self.tip_items:
            c.delete(it)
        self.tip_items = []
        pin, box = self._hit(event)
        if pin is None:
            c.configure(cursor="hand2" if box is not None else "")
            if box is not None and self.boxes[box].logic is not None:
                lgs = self.boxes[box].logic
                lines = [l.text for l in lgs[:6]] + (["... %d more" % (len(lgs) - 6)] if len(lgs) > 6 else [])
                self._tip(event, lines)
            return
        c.configure(cursor="hand2")
        idx, p, x, y, side = pin
        lines = ["%s  %s %s" % (p.name, p.direction, p.type_text or "")]
        w = p.width_label()
        if w:
            lines[0] += "  [%s bits]" % w if w.isdigit() else "  " + w
        if idx >= 0:
            lines.append("connected to: %s" % ("(open)" if not p.expr else p.expr))
        if p.cond:
            lines.append("under `" + p.cond)
        self._tip(event, lines)

    def _tip(self, event, lines):
        c = self.canvas
        x0, y0 = c.canvasx(event.x) + 14, c.canvasy(event.y) + 14
        t = c.create_text(x0 + 6, y0 + 4, anchor="nw", text="\n".join(lines),
                          font=self.fonts.get(12, False, False), fill="#111")
        bb = c.bbox(t)
        r = c.create_rectangle(bb[0] - 5, bb[1] - 3, bb[2] + 5, bb[3] + 3, fill="#fffbe6",
                               outline="#d4b106")
        c.tag_raise(t, r)
        self.tip_items = [r, t]

    def _restore_highlight(self):
        idx, name, side = self.hl_key
        for rec in self.pin_items.values():
            if rec[0] == idx and rec[1].name == name and rec[4] == side:
                self.highlight_net(rec)
                return
        self.hl_key = None

    def clear_highlight(self, forget=True):
        if forget:
            self.hl_key = None
        for it in self.hl_items:
            self.canvas.delete(it)
        self.hl_items = []

    def highlight_net(self, pinrec):
        self.clear_highlight()
        idx, p, x, y, side = pinrec
        self.hl_key = (idx, p.name, side)
        names = p.nets if idx >= 0 else frozenset((p.name,))
        if not names:
            self.set_status("%s is not connected" % p.name)
            return
        c = self.canvas
        z = self.zoom
        names = set(names)
        grew = True
        while grew:  # a pass-through (assign a = b) joins its nets
            grew = False
            for b in self.boxes:
                if b.kind == "logic_pass" and b.logic is not None and len(b.logic) == 1:
                    nets = set(n for p in b.pins for n in p.nets)
                    if nets & names and not nets <= names:
                        names |= nets
                        grew = True
        eps = self._endpoints()
        hit = []
        for nname in names:
            for e in eps.get(nname, []):
                if e not in hit:
                    hit.append(e)
        src = (x, y, side, True, idx)
        for e in hit:
            r = 6 * z
            self.hl_items.append(c.create_oval(e[0] * z - r, e[1] * z - r, e[0] * z + r, e[1] * z + r,
                                               outline=HILITE, width=max(1, 2.5 * z)))
            if (e[0], e[1]) != (x, y):
                self.hl_items.append(self._route(src, e, HILITE, max(1.5, 2.2 * z), ()))
        # interface instances referenced by name
        for b in self.boxes:
            if b.inst.name in names:
                self.hl_items.append(c.create_rectangle(b.x * z - 4, b.y * z - 4, (b.x + b.w) * z + 4,
                                                        (b.y + b.h) * z + 4, outline=HILITE,
                                                        width=max(1, 2.5 * z)))
        self.set_status("net %s: %d connection(s)" % (", ".join(sorted(names)), len(hit)))

    # --------------------------------------------------------- right side
    def focus_unit(self, u):
        self.focus = ("unit", u.name)
        self._fill_right(u, None, None)

    def focus_box(self, b, select_port=None):
        self.focus = ("inst", b)
        if b.group:
            self._fill_right(b.unit, None, b)
        else:
            self._fill_right(b.unit, b, None)
        if select_port and self.ports.exists("p:" + select_port):
            self.ports.selection_set("p:" + select_port)
            self.ports.see("p:" + select_port)

    def open_focus(self):
        if self.focus and self.focus[0] == "inst":
            self.descend(self.focus[1])
        elif self.focus and self.focus[0] == "unit" and self.focus[1] in self.design.units:
            self.show_path([(self.focus[1], self.focus[1])])

    def _fill_right(self, u, box, group_box):
        d = self.design
        tv = self.ports
        tv.delete(*tv.get_children())
        self.params.delete(*self.params.get_children())
        self.insts.delete(*self.insts.get_children())
        self.gen_unit = u if (u is not None and u.kind in ("module", "program", "interface", "checker")) else None
        if box is not None and box.logic is not None:
            lgs = box.logic
            head = "%s\n%s:%d" % (box.title, os.path.basename(lgs[0].file), lgs[0].line)
            if len(lgs) > 1:
                head += "  (+%d more)" % (len(lgs) - 1)
            head += "\n" + "\n".join(l.text for l in lgs[:4]) + ("\n..." if len(lgs) > 4 else "")
            self.port_info.config(text=head)
            self._fill_ports_from_pins(None, box.pins, with_net=False)
            self.show_source(lgs[0].file, lgs[0].line, switch=False)
            self.gen_unit = None
            self.gen_title.config(text="Module: -")
            return
        if box is not None:
            inst = box.inst
            head = "instance %s%s of %s  [%s]\n%s:%d" % (inst.name, inst.array, inst.type_name, box.kind,
                                                           os.path.basename(inst.file), inst.line)
            if inst.gen:
                head += "   generate: " + inst.gen
            if inst.cond:
                head += "   `ifdef: " + inst.cond
            self.port_info.config(text=head)
            self._fill_ports_from_pins(box.unit, box.pins, with_net=True)
            if u is not None:
                parent = self.current_unit()
                penv = d.param_env(parent) if parent is not None else None
                self._fill_params(u, inst.params, penv)
            elif inst.params:
                for i, (n, v) in enumerate(inst.params):
                    self.params.insert("", "end", text=n or "#%d" % i, values=("override", "", v, ""))
            self.show_source(inst.file, inst.line, switch=False)
        elif u is not None:
            users = sorted(d.parents.get(u.name, ()))
            head = "%s %s\n%s:%d" % (u.kind, u.name, os.path.basename(u.file), u.line)
            if group_box is not None:
                head = "%d instances of %s %s\n%s:%d" % (len(group_box.group), u.kind, u.name,
                                                         os.path.basename(u.file), u.line)
            if users:
                head += "\nused in: " + ", ".join(users[:8]) + (" ..." if len(users) > 8 else "")
            notes = d.notes_for(u) if u.kind != "package" else []
            if notes:
                head += "\n" + "\n".join("\u26a0 " + n for n in notes[:5])
                if len(notes) > 5:
                    head += "\n\u26a0 ... %d more (Files tab)" % (len(notes) - 5)
            if u.kind == "package":
                head += "\n%d typedefs, %d parameters" % (len(u.typedefs), len(u.params))
            self.port_info.config(text=head)
            if u.kind == "interface":
                self._fill_interface(u)
            elif u.kind == "package":
                self._fill_package(u)
            else:
                self._fill_ports_from_pins(u, unit_pins(d, u), with_net=False)
            self._fill_params(u, None, None)
            self.show_source(u.file, u.line, switch=False)
        else:
            name = group_box.inst.type_name if group_box else (box.inst.type_name if box else "?")
            self.port_info.config(text="%s: no definition found (black box)" % name)
        # instances of the current canvas module (or the focused unit)
        target = u if u is not None else None
        if target is not None:
            self._fill_instances(target)
        self.gen_title.config(text="Module: %s" % (self.gen_unit.name if self.gen_unit else "-"))
        if self.gen_unit is not None and (not self.gen_prefix.get() or self._last_gen_unit != self.gen_unit.name):
            self.gen_prefix.set(self.gen_unit.name)
        self._last_gen_unit = self.gen_unit.name if self.gen_unit else None

    _last_gen_unit = None

    def _fill_ports_from_pins(self, unit, pins, with_net):
        tv = self.ports
        d = self.design
        for p in pins:
            iid = "p:" + p.name
            if tv.exists(iid):
                iid += "#"
            net = ""
            if with_net:
                net = "(open)" if not p.expr else p.expr
            w = p.width_label()
            tv.insert("", "end", iid=iid, text=p.name,
                      values=(p.direction, p.type_text, w or ("" if p.is_interface else "1"), net, p.cond),
                      tags=(p.direction,))
            if unit is not None and p.port is not None and not p.is_interface:
                self._add_members(iid, p.port.dtype, unit, 0)
            elif p.is_interface and p.port is not None:
                iu = d.units.get(p.port.dtype)
                if iu is not None:
                    mp = iu.modports.get(p.port.modport or "", None)
                    sigs = mp if mp else [(None, s.name) for s in iu.signals]
                    for k, (dirn, sname) in enumerate(sigs):
                        tv.insert(iid, "end", iid="%s.%d" % (iid, k), text=sname,
                                  values=(dirn or "", "", "", "", ""), tags=("member",))

    def _add_members(self, parent_iid, dtype, unit, depth):
        if depth > 4:
            return
        d = self.design
        td = d.struct_members(dtype, unit)
        if td is None:
            td2 = d.lookup_typedef(dtype, unit)
            if td2 is not None and td2.kind == "enum":
                self.ports.insert(parent_iid, "end", iid=parent_iid + ".enum",
                                  text="enum " + td2.base, values=("", ", ".join(td2.items)[:120], "", "", ""),
                                  tags=("member",))
            return
        env, su = d.typedef_env(td)
        for (mt, packed, mname, unpacked) in td.members:
            w = d.type_width(mt, packed, su, env)
            iid = "%s.%s" % (parent_iid, mname)
            if self.ports.exists(iid):
                continue
            self.ports.insert(parent_iid, "end", iid=iid, text=mname,
                              values=("", (mt + " " + "".join(packed)).strip() + "".join(unpacked),
                                      "" if w is None else w, "", ""), tags=("member",))
            self._add_members(iid, mt, su, depth + 1)

    def _fill_interface(self, u):
        tv = self.ports
        d = self.design
        env = d.param_env(u)
        for p in u.ports:
            w = d.port_width(u, p, env)
            tv.insert("", "end", iid="p:" + p.name, text=p.name,
                      values=(p.direction or "", p.type_text(), w if w is not None else "?", "", p.cond),
                      tags=(p.direction or "?",))
        sig = tv.insert("", "end", iid="sigs", text="signals", values=("", "", "", "", ""), open=True)
        for s in u.signals:
            w = d.port_width(u, s, env)
            tv.insert(sig, "end", iid="s:" + s.name, text=s.name,
                      values=("", s.type_text(), w if w is not None else "?", "", s.cond))
        for name, items in u.modports.items():
            mp = tv.insert("", "end", iid="mp:" + name, text="modport " + name, values=("", "", "", "", ""))
            for k, (dirn, sname) in enumerate(items):
                tv.insert(mp, "end", iid="mp:%s:%d" % (name, k), text=sname,
                          values=(dirn or "", "", "", "", ""), tags=(dirn if dirn in DIR_COLOUR else "member",))

    def _fill_package(self, u):
        tv = self.ports
        d = self.design
        for t in u.typedefs:
            w = d.typedef_width(t)
            iid = "t:" + t.name
            tv.insert("", "end", iid=iid, text=t.name,
                      values=(t.kind, t.base if t.kind != "struct" else ("packed" if t.packed else ""),
                              "" if w is None else w, "", ""))
            if t.kind in ("struct", "union"):
                self._add_members(iid, t.name, u, 0)
            elif t.kind == "enum":
                tv.insert(iid, "end", text="items", values=("", ", ".join(t.items)[:200], "", "", ""),
                          tags=("member",))

    def _fill_params(self, u, overrides, parent_env):
        d = self.design
        env = d.param_env(u, overrides, parent_env)
        over = set()
        if overrides:
            plain = [p for p in u.params if not p.local]
            pos = 0
            for n, v in overrides:
                if n is None:
                    if pos < len(plain):
                        over.add(plain[pos].name)
                    pos += 1
                else:
                    over.add(n)
        omap = {}
        if overrides:
            plain = [p for p in u.params if not p.local]
            for k, (n, v) in enumerate(overrides):
                omap[n if n is not None else (plain[k].name if k < len(plain) else "#%d" % k)] = v
        for p in u.params:
            val = omap.get(p.name, p.value)
            tags = ("local",) if p.local else (("over",) if p.name in over else ())
            ev = show(env[p.name]) if p.name in env else ""
            self.params.insert("", "end", text=p.name,
                               values=("type" if p.is_type else p.kind, p.dtype, val, ev), tags=tags)

    def _fill_instances(self, u):
        tv = self.insts
        d = self.design
        if not u.instances:
            tv.insert("", "end", text="(no instances in %s)" % u.name)
            return
        limit = 3000
        for i, inst in enumerate(u.instances[:limit]):
            kind = d.inst_kind(inst)
            iid = "i%d" % i
            where = "%s:%d" % (os.path.basename(inst.file), inst.line)
            tv.insert("", "end", iid=iid, text=inst.name + inst.array, values=(inst.type_name, kind, where),
                      tags=(self._tag(kind),))
            for k, (n, e) in enumerate(inst.conns[:200]):
                tv.insert(iid, "end", iid="%s.%d" % (iid, k), text="." + (n or "#%d" % k),
                          values=(e or "(open)", "", ""), tags=("conn",))
        if len(u.instances) > limit:
            tv.insert("", "end", text="... %d more" % (len(u.instances) - limit))
        self._inst_unit = u

    def _insts_open(self, event=None):
        sel = self.insts.selection()
        if not sel or not sel[0].startswith("i") or "." in sel[0]:
            return
        i = int(sel[0][1:])
        u = getattr(self, "_inst_unit", None)
        if u is None:
            return
        inst = u.instances[i]
        cu = self.current_unit()
        if cu is not None and cu.name == u.name:
            self.show_path(self.path + [(inst.name, inst.type_name)])
        elif inst.type_name in self.design.units:
            self.show_path([(u.name, u.name), (inst.name, inst.type_name)])

    def _ports_dbl(self, event=None):
        sel = self.ports.selection()
        if not sel:
            return
        iid = sel[0]
        if iid.startswith("p:"):
            name = iid[2:].rstrip("#")
            for it, rec in self.pin_items.items():
                idx, p, x, y, side = rec
                if p.name == name and ((self.focus and self.focus[0] == "inst" and
                                        idx == self.focus[1].idx) or
                                       (self.focus and self.focus[0] == "unit" and idx < 0)):
                    self.highlight_net(rec)
                    break

    def copy_ports(self):
        lines = []
        for iid in self.ports.get_children():
            v = self.ports.item(iid)
            vals = v["values"]
            lines.append("\t".join([str(v["text"])] + [str(x) for x in vals]))
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(lines))
        self.set_status("Port list copied")

    def copy_inst_template(self):
        u = self.gen_unit
        if u is None:
            return
        plist = [p for p in u.params if not p.local]
        s = u.name + " "
        if plist:
            s += "#(\n" + ",\n".join("  .%s(%s)" % (p.name, p.value) for p in plist) + "\n) "
        s += "u_%s (\n" % u.name
        width = max([len(p.name) for p in u.ports] + [1])
        s += ",\n".join("  .%s(%s)" % (p.name.ljust(width), p.name.ljust(width)) for p in u.ports)
        s += "\n);\n"
        self.root.clipboard_clear()
        self.root.clipboard_append(s)
        self.set_status("Instantiation template for %s copied" % u.name)

    # ------------------------------------------------------------ source
    def show_source(self, path, line, switch=True):
        t = self.src_text
        if not path or not os.path.isfile(path):
            return
        cur = getattr(self, "_src_shown", None)
        if cur != path:
            try:
                size = os.path.getsize(path)
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    if size > 4 * 1024 * 1024:
                        text_lines = []
                        for k, l in enumerate(f, 1):
                            if line - 1500 <= k <= line + 1500:
                                text_lines.append(l)
                            elif k > line + 1500:
                                break
                        first = max(1, line - 1500)
                    else:
                        text_lines = f.readlines()
                        first = 1
            except OSError:
                return
            t.configure(state="normal")
            t.delete("1.0", "end")
            numbered = "".join("%6d  %s" % (first + k, l if l.endswith("\n") else l + "\n")
                               for k, l in enumerate(text_lines))
            t.insert("1.0", numbered)
            if len(numbered) < 2000000:
                self._highlight(t, numbered)
            self._src_shown = path
            self._src_first = first
            t.configure(state="disabled")
        first = getattr(self, "_src_first", 1)
        rel = line - first + 1
        t.tag_remove("here", "1.0", "end")
        t.tag_add("here", "%d.0" % rel, "%d.0" % (rel + 1))
        t.see("%d.0" % min(rel + 15, int(t.index("end").split(".")[0])))
        t.see("%d.0" % max(rel - 3, 1))
        self.src_label.config(text="%s : %d" % (short_path(path), line))
        if switch:
            self.right.select(4)

    # ---------------------------------------------------------- generate
    def do_generate(self):
        u = self.gen_unit
        if u is None:
            messagebox.showinfo("Generate", "Select a module first (click its box or pick it in Modules).")
            return
        g = Generator(self.design, u, self.gen_prefix.get().strip() or u.name)
        self.gen_results = {}
        names = []
        for k, label in GENERATORS:
            if not self.gen_vars[k].get():
                continue
            try:
                txt = g.generate(k)
            except Exception:
                txt = "// generator failed:\n// " + traceback.format_exc().replace("\n", "\n// ")
            fname = g.filename(k)
            self.gen_results[fname] = txt
            names.append(fname)
        self.gen_pick.configure(values=names)
        if names:
            self.gen_pick.set(names[0])
            self._show_generated()
        self.set_status("Generated %d file(s) for %s" % (len(names), u.name))

    def _show_generated(self):
        name = self.gen_pick.get()
        txt = self.gen_results.get(name, "")
        t = self.gen_text
        t.delete("1.0", "end")
        t.insert("1.0", txt)
        self._highlight(t, txt)

    def copy_generated(self):
        txt = self.gen_text.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(txt)
        self.set_status("Copied %s" % self.gen_pick.get())

    def save_generated(self):
        name = self.gen_pick.get()
        if not name:
            return
        p = filedialog.asksaveasfilename(initialfile=name, defaultextension=os.path.splitext(name)[1])
        if p:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(self.gen_text.get("1.0", "end-1c"))
            self.set_status("Saved %s" % p)

    def save_all_generated(self):
        if not self.gen_results:
            self.do_generate()
        if not self.gen_results:
            return
        dname = filedialog.askdirectory(title="Save generated files to")
        if not dname:
            return
        for name, txt in self.gen_results.items():
            with open(os.path.join(dname, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(txt)
        self.set_status("Saved %d files to %s" % (len(self.gen_results), dname))

    # --------------------------------------------------------- file menu
    def open_files(self):
        ps = filedialog.askopenfilenames(title="Open SystemVerilog files", filetypes=SRC_TYPES)
        if ps:
            self.load(list(ps) + self._incdir_args())

    def open_filelist(self):
        p = filedialog.askopenfilename(title="Open filelist", filetypes=[("Filelist", "*.f *.vc *.lst"), ("All", "*.*")])
        if p:
            self.load(["-f", p])

    def open_folder(self):
        p = filedialog.askdirectory(title="Open folder (scanned recursively)")
        if p:
            self.load([p])

    def _incdir_args(self):
        if self.design is None:
            return []
        return ["+incdir+" + d for d in self.design.src.incdirs]

    def edit_skip_list(self):
        """Edit the .rtlgraphignore that applies here, then re-read the sources."""
        from .filelist import SKIP_FILE, SkipList
        cands = list(self.design.src.skip.files) if self.design is not None else []
        path = cands[0] if cands else os.path.join(os.getcwd(), SKIP_FILE)
        win = tk.Toplevel(self.root)
        win.title("Skip list - " + short_path(path))
        win.transient(self.root)
        win.geometry("560x420")
        ttk.Label(win, padding=(8, 6), wraplength=540, justify="left", text=(
            "Files, folders and modules rtlgraph should not read, one per line, like .gitignore "
            "and relative to this file's folder:\n"
            "    stubs/      tb/**      *_bb.v      module:vendor_*\n"
            "Saving re-reads the design. Lines starting with # are comments.")).pack(fill="x")
        if len(cands) > 1:
            ttk.Label(win, padding=(8, 0), foreground="#666", text="Also in use: " + ", ".join(
                short_path(c) for c in cands[1:])).pack(fill="x")
        txt = tk.Text(win, font=(self.fonts.mono, 10), undo=True)
        txt.pack(fill="both", expand=True, padx=8, pady=4)
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                txt.insert("1.0", f.read())

        def save():
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                f.write(txt.get("1.0", "end-1c").rstrip("\n") + "\n")
            win.destroy()
            self.set_status("Saved %s; re-reading the design" % short_path(path))
            if self.design is not None:
                self.load(self.args)
        bar = ttk.Frame(win, padding=(8, 4))
        bar.pack(fill="x")
        ttk.Button(bar, text="Save and re-read", command=save).pack(side="right")
        ttk.Button(bar, text="Cancel", command=win.destroy).pack(side="right", padx=4)

    def add_incdir(self):
        p = filedialog.askdirectory(title="Add include directory")
        if p and self.design is not None:
            self.design.src.add_incdir(p)
            self.args.append("+incdir+" + p)
            self.design.cache.clear()
            self.reload()

    def save_session(self):
        if self.design is None:
            return
        p = filedialog.asksaveasfilename(defaultextension=".json", initialfile="rtlgraph_session.json",
                                         filetypes=[("rtlgraph session", "*.json")])
        if not p:
            return
        data = {"cwd": os.getcwd(), "args": self.args, "forced": self.design.forced,
                "path": self.path}
        with open(p, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        self.set_status("Session saved to %s" % p)

    def load_session(self, p=None):
        if p is None:
            p = filedialog.askopenfilename(filetypes=[("rtlgraph session", "*.json"), ("All", "*.*")])
        if not p:
            return
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("cwd") and os.path.isdir(data["cwd"]):
            os.chdir(data["cwd"])
        self.design = None
        self.path = [tuple(x) for x in data.get("path", [])]
        self.args = data.get("args", [])
        src = parse_args(self.args)
        self.design = Design(src, default_cache_dir() if self.use_cache else None)
        self.design.forced = data.get("forced", {})
        self.reload()

    def export_ps(self):
        p = filedialog.asksaveasfilename(defaultextension=".ps", filetypes=[("PostScript", "*.ps *.eps")])
        if not p:
            return
        c = self.canvas
        bb = c.bbox("all")
        if bb:
            c.postscript(file=p, x=bb[0], y=bb[1], width=bb[2] - bb[0], height=bb[3] - bb[1], colormode="color")
            self.set_status("Saved %s" % p)

    def export_tikz(self):
        u = self.gen_unit or self.current_unit()
        if u is None:
            return
        txt = Generator(self.design, u).gen_tikz()
        p = filedialog.asksaveasfilename(initialfile=u.name + "_symbol.tex", defaultextension=".tex")
        if p:
            with open(p, "w", encoding="utf-8", newline="\n") as f:
                f.write(txt)
            self.set_status("Saved %s" % p)


def run(args=None, top=None, session=None, use_cache=True, force=(), undef=()):
    forced = {}
    for f in force or ():
        k, _, v = f.partition("=")
        forced[k] = v
    for u in undef or ():
        forced[u] = None
    try:
        root = tk.Tk()
    except tk.TclError as ex:  # e.g. no $DISPLAY over ssh
        from . import GuiUnavailable
        raise GuiUnavailable(str(ex))
    app = App(root, args, top, use_cache, forced)
    if session:
        root.after(60, lambda: app.load_session(session))
    root.mainloop()
