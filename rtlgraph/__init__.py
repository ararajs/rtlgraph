"""rtlgraph: SystemVerilog hierarchy viewer and port-struct/interface generator."""

__version__ = "0.1.0"


class GuiUnavailable(Exception):
    """The window can't open here (no Tkinter, or no display)."""
