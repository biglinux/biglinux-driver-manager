"""Make the core, shipped by big-driver-manager-cli, importable.

The interface only draws; detection, the driver database and everything that
changes the system live in big-driver-manager-cli. Import this module before
anything from ``core``.
"""

import sys
from pathlib import Path

_APP_DIR = Path(__file__).resolve().parent
_INSTALLED = _APP_DIR.parent / "big-driver-manager-cli"
_CHECKOUT = (
    _APP_DIR.parents[2].parent
    / "big-driver-manager-cli/usr/share/big-driver-manager-cli"
)

# A checkout has no installed core beside it, so it never runs one by mistake.
CORE_DIR = _INSTALLED if _INSTALLED.is_dir() else _CHECKOUT

sys.path.insert(0, str(CORE_DIR))
