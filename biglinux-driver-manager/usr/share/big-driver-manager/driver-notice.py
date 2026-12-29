"""Offers the drivers this computer lacks.

    python3 driver-notice.py             all of them, after the login
    python3 driver-notice.py VID:PID     those of a USB device just plugged in

big-driver-manager-check.timer starts the first, and udev the second for a
device a listed driver is for. Nothing is shown when nothing is missing.
"""

import sys
import time
from pathlib import Path

import core_path  # noqa: F401  (must precede the ui and core imports)
from core import devices, driver_database, driver_matching, pacman
from core.constants import CONFIG_DIR
from ui.state_file import read_ignored

IGNORED_FILE = f"{CONFIG_DIR}/ignored_devices.json"
# When a check after the login last showed something.
SHOWN_FILE = Path(CONFIG_DIR, "login_check_shown")
_SECONDS_BETWEEN_CHECKS = 3600


def missing_drivers(plugged_in: str | None) -> list[driver_matching.Suggestion]:
    """What the person was not asked to leave out, for the device *plugged_in*
    or for the whole computer."""
    ignored = {key.upper() for key in read_ignored(IGNORED_FILE)}
    found = driver_matching.suggestions(
        driver_database.load(),
        devices.scan_devices(),
        set() if plugged_in else devices.missing_firmware(),
        pacman.installed_versions(),
    )
    return [
        suggestion
        for suggestion in found
        if suggestion.key.upper() not in ignored
        and (plugged_in is None or suggestion.key == plugged_in.upper())
    ]


def _shown_recently() -> bool:
    try:
        return time.time() - SHOWN_FILE.stat().st_mtime < _SECONDS_BETWEEN_CHECKS
    except FileNotFoundError:
        return False


def main() -> None:
    plugged_in = sys.argv[1] if len(sys.argv) > 1 else None
    if plugged_in is None and _shown_recently():
        return
    found = missing_drivers(plugged_in)
    if not found:
        return
    # Most runs end above: GTK is loaded only to show something.
    from ui.driver_notice import DriverNotice
    from ui.launch import run_window

    # A device told about on plugging it in is not told about again by the
    # check that follows the login.
    SHOWN_FILE.parent.mkdir(parents=True, exist_ok=True)
    SHOWN_FILE.touch()
    run_window(lambda app: DriverNotice(app, found, IGNORED_FILE))


if __name__ == "__main__":
    main()
