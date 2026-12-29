"""Starts the graphical interface."""

import signal
import sys

import core_path  # noqa: F401  (must precede the ui and core imports)
from ui.application import Application

if __name__ == "__main__":
    # Ctrl+C in the terminal ends the program at once.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    sys.exit(Application().run(sys.argv))
