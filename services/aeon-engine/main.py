#!/usr/bin/env python3
"""Launch the existing AEON Tkinter application.

The application implementation currently lives in aeon.py. Keep this stable
entry point for the documented `python main.py` command without importing
the nonexistent aeon.core.app module.
"""

from pathlib import Path
import runpy


if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).with_name("aeon.py")), run_name="__main__")
