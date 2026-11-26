#!/usr/bin/env python3
"""Launch the AEON Tkinter application."""

import tkinter as tk

from aeon import AEONApp


def main() -> None:
    """Create the root window and start the Tk event loop."""
    root = tk.Tk()
    AEONApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
