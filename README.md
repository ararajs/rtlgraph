# rtlgraph

> **Note:** It's 100% AI made, and it's for my own use case.

A small SystemVerilog hierarchy viewer. Point it at your sources or filelist and it shows each module as a box with its ports, the instances inside it as smaller boxes, and lets you click down through the hierarchy. For any module it can also write out input/output structs, an interface, and the helper modules that convert between wires, structs and interfaces.

It is plain Python 3 (3.7 or newer) with Tkinter for the window. There are no other packages to install, so it runs the same on a Linux server as on Windows. If a machine's Python has no Tkinter, everything except the window still works from the command line (see below).

![Main view](docs/main.png)

## Running it

```
python -m rtlgraph -f files.f
python -m rtlgraph rtl/ +incdir+rtl/include +define+FPGA --top soc_top
```

Run it from the folder that holds the `rtlgraph` package, put that folder on `PYTHONPATH`, or use `python /path/to/run_rtlgraph.py` from anywhere. Sources are given the way you give them to a simulator: files, folders (scanned recursively), `-f`/`-F` filelists, `+incdir+`, `-I`, `+define+`, `-D`, `-y` library folders with `+libext+`, and `-v` library files. Environment variables like `$PROJ_ROOT` work inside filelists. You can also open files, a filelist or a folder from the File menu.

A folder is scanned all the way down, with no depth limit. Symlinked folders are followed too, each real folder only once, so a link that points back up the tree can't loop. The scan reads `.sv .v .svp .vp .vg .vo .svi .sva` files. Headers (`.svh`, `.vh`, …) are read when something `` `include ``s them. Folders whose names start with a dot are skipped, and so is anything in `.rtlgraphignore` (see below). To scan other extensions, add `+srcext+.vs+.vlib`. If a file you expect isn't showing up, ask: `--why path/to/file.sv` says whether it was read, and if not, exactly what stopped it. Folders that can't be opened are listed in the warnings.

## Finding your way around

The canvas shows the current module as a large frame with its ports on the outside. Inputs are on the left, outputs on the right, interface ports in green. Each instance inside is a box with its own pins, and the grey text next to each pin is what it is connected to.

Click a box to see that instance in the Ports tab on the right, with widths worked out from the parameters it was given. Double-click to go into it, and use Up or the path buttons along the top to come back. Clicking a pin highlights every pin on the same net, with the wire drawn through the gaps between boxes so it never runs over one. Struct ports open up into their members, and interface ports list the signals of their modport.

![Inside an instance](docs/into.png)

To get around big modules, the mouse wheel (or `+` and `-`) zooms in and out at the cursor, `F` or `0` fits the whole module in the window, and `1` goes back to actual size. Drag to pan. Ctrl+wheel and Shift+wheel scroll up/down and sideways. The current zoom is shown next to the + and − buttons.

## Internal logic

The schematic also shows the logic inside a module, without the actual expressions. Each `assign` and `always` block becomes a cloud, with the signals it reads on the left and the ones it drives on the right. Flops (`always_ff`, or `always @(posedge ...)`) are drawn in teal, with a small clock mark on the clock pin. An `assign` that only copies or concatenates signals, such as `assign q = sr[N-1]` or `assign a = {b, c}`, is drawn as a dashed "pass" pill. A constant tie is drawn as a "tie" pill. Clicking a net follows it through pass-throughs, so you can trace a signal across a renaming. Hover over a cloud to see its source line, or click it to see its signals on the right.

Assigns with identical connections are merged into one shape marked with a count. A module with more than 60 of these shapes gets one cloud each for registers, other logic and pass-throughs. Untick "Logic" in the toolbar to hide all of it.

![Internal logic](docs/logic.png)

The Hierarchy tab on the left is the full instance tree, the Modules tab is a searchable list of every module, interface, package and UDP, and the Files tab lists what was parsed along with any warnings. Gate primitives (`and`, `nand`, `bufif1` ...) and UDPs show up as their own kinds of box. Instances of modules the tool has not seen are drawn dashed, with whatever port names the connections give away.

Large netlists are handled by grouping. A module with more than 250 instances is drawn as one box per cell type with a count, and the hierarchy tree does the same for very large modules. A 14 MB netlist with 200,000 cell instances parses in about 6 seconds. After that the parse is kept in `~/.cache/rtlgraph`, so the next launch takes well under a second. Use `--no-cache` to turn that off.

## Defines

The Defines tab lists every macro the design checks with `` `ifdef ``, `` `ifndef `` or `` `elsif ``, plus the ones it defines. Double-click a macro to force it on or off, and the design is re-parsed straight away, so ports and instances inside those branches come and go. Only the files that actually look at that macro are parsed again. "As in source" drops your override. Include guards are hidden unless you tick the box.

Ports and instances that sit inside an `` `ifdef `` carry the condition as a small orange tag, so you can see what depends on what.

![Defines](docs/defs.png)

## Generating structs, interfaces and helpers

Select a module and open the Generate tab. It writes:

- `M_pkg` with `M_in_t` (all inputs) and `M_out_t` (all outputs)
- `M_if`, an interface with every port signal and `dut`, `tb`, `mon` and `drv` modports
- `M_wire2struct` and `M_struct2wire`, which convert both structs at once
- one converter per struct and direction:
  - `M_in_struct2wires`: `M_in_t` as an input, its wires as outputs
  - `M_in_wires2struct`: the wires as inputs, `M_in_t` as an output
  - `M_out_struct2wires`: `M_out_t` as an input, its wires as outputs
  - `M_out_wires2struct`: the wires as inputs, `M_out_t` as an output
- `M_wire2if` and `M_if2wire`
- `M_struct_wrap` and `M_if_wrap`, copies of M with struct or interface ports that instantiate the original
- a TikZ block symbol of the module, for LaTeX documents

If the module already has an interface port, no interface is generated and the struct code leaves those ports out with a note. Inout ports stay out of the structs. When port widths depend on parameters, the package gets localparams with the default values, since a struct needs fixed widths. The interface helpers keep the parameters. The generated code passes a Verilator `-Wall` lint in the tests.

![Generate](docs/gen.png)

## Skipping files and modules

When you point rtlgraph at a whole folder, it also picks up things you don't want: testbenches, synthesis stubs, old copies. Put a `.rtlgraphignore` in the folder and list them, one per line, the same way as a `.gitignore`:

```
# not for rtlgraph
stubs/              # a folder, anywhere below
tb/**               # everything under tb/
*_bb.v              # a file name, anywhere below
rtl/old/*.sv        # a path from this file's folder
module:vendor_*     # a module: not read, drawn as a grey black box, not reported as missing
```

The file is read automatically from the folder you run in, from any folder you give on the command line (and the folders below it), and from the folder of each filelist. `--skip FILE` adds another list in the same format. In the window, File → "Skip list…" edits it and re-reads the design. Skipped files are never opened. They're listed under "not read" in the Files tab, and in `--warnings`.

The warnings always list every definition of a module, interface or package that's defined more than once, and say which copy is in use. They do the same for a macro `` `define ``d with different values in different places. To use a different copy, add the ones you don't want to `.rtlgraphignore`.

## Command line without the window

Add `--headless` to any command, or set `RTLGRAPH_HEADLESS=1` once in your shell, and rtlgraph never loads Tkinter. With no other option it prints the instance tree. You don't strictly need the flag: if Tkinter is missing, or there is no display (an ssh session without X, say), rtlgraph says so and prints the tree instead of failing.

```
python -m rtlgraph -f files.f --headless             # instance tree of every top
python -m rtlgraph -f files.f --tree                 # same, explicitly
python -m rtlgraph -f files.f --ports sync_fifo      # parameters and ports
python -m rtlgraph -f files.f --detail soc_top       # every instance's pin connections + internal logic
python -m rtlgraph -f files.f --defines              # macros and their state
python -m rtlgraph -f files.f --check                # instances in the source that weren't read, and why
python -m rtlgraph -f files.f --gen sync_fifo --out gen/ --what pkg,intf,if2wire
python -m rtlgraph -f files.f --undef HAS_DEBUG --tree
```

`--detail` is the text version of the schematic. It lists each instance with its parameter overrides, every pin with its direction, width and what it connects to, and then the internal logic as `kind name  reads -> writes` lines, with the clocks for flops.

```
module soc_top  (rtl/soc_top.sv:2)
  u_fifo : sync_fifo #(WIDTH=32, DEPTH=32)
      input     clk          <- clk
      input     wdata [32]   <- din
      output    full         -> full
      ...
  internal logic:
    assign               full, empty -> busy   (line 57)
    ff      p_din_q      clk, rst_n, busy, din -> din_q   clock: clk, rst_n   (line 58)
```

## How it works and its limits

It is not a full SystemVerilog compiler. A preprocessor handles `` `define `` (with arguments, defaults, ` `` ` pasting), `` `ifdef `` / `` `elsif `` / `` `else `` (including the newer `` `ifdef (A && !B) `` form) and `` `include ``. A structural parser then picks out modules, interfaces, packages, ports (ANSI and old style), parameters, typedefs (struct, union, enum), modports and instances, including those inside generate blocks. Everything else, like always blocks, functions, classes and assertions, is skipped over.

File order doesn't matter. All files are read first, and only then are instances matched to modules, interfaces, packages and types. Macros carry from one file to the next as in a single compilation unit. If a file uses or `` `ifdef ``s a macro before its `` `define `` has been read, that file is parsed again with the definition from wherever it is, and you get a warning saying so. That includes headers in a scanned folder that nothing `` `include ``s. A file never borrows a macro it defines itself, so include guards behave normally, and macros you force on or off in the Defines tab always win. If a module is defined twice and one copy is an empty stub or black box, the real one is used. Anything still missing at the end, like a module, interface, package or macro with no definition, is listed in the warnings (`--warnings`, or the Files tab). `--detail` and the Ports tab also note other copies of a module and any `` `ifdef `` regions inside it that are switched off.

Widths are worked out from parameter values and package constants, including `$clog2` and parameter overrides on instances. It does not elaborate generate loops, so an instance inside a `for` generate is drawn once, tagged with the block name and `[*]` (e.g. `gen:g_lane[*]`) to show it repeats.

If some instances seem to be missing, run `--check`. It scans each module's source for lines that look like instances but weren't read, and gives the reason. The usual reasons are an `` `ifdef `` that's switched off, or a macro that isn't defined. A call to an undefined macro like `` `ASSERT(...) `` or `` `FF(...) `` is left out with a warning. It's never mistaken for an instance and never swallows the next line. `--detail` and the Ports tab show the same notes for one module. `bind` statements are skipped on purpose: the instance they add belongs to the target module, not to the module where the `bind` sits. Connections are shown as written, and nets are matched by name, so `a[3]` and `a[5]` count as the same net `a` when highlighting.

## Tests

```
python -m unittest discover -s tests
```

The example design used in the screenshots is in `examples/`, and `tests/data/tricky.sv` collects the awkward cases.

## License

[MIT](LICENSE). Copyright (c) 2026 Aravind Raj Swaminathan (ararajs).
