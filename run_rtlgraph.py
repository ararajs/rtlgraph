#!/usr/bin/env python3
"""Run rtlgraph without installing:  python run_rtlgraph.py -f files.f"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from rtlgraph.cli import main  # noqa: E402

sys.exit(main())
