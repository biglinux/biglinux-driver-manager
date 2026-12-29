"""The interface's tests run on the real GTK, on a Broadway display of their
own: no window reaches the desktop, and none is needed."""

import atexit
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import gi
import pytest

_DISPLAY = 7
_runtime = Path(tempfile.mkdtemp(prefix="bdm-test-display-"))
atexit.register(shutil.rmtree, _runtime, ignore_errors=True)

for name in ("DISPLAY", "WAYLAND_DISPLAY"):
    os.environ.pop(name, None)
os.environ |= {
    "XDG_RUNTIME_DIR": str(_runtime),
    "GDK_BACKEND": "broadway",
    "BROADWAY_DISPLAY": f":{_DISPLAY}",
    "GSK_RENDERER": "cairo",
    # Nothing of the desktop's: its services, its settings, its theme.
    "DBUS_SESSION_BUS_ADDRESS": "disabled:",
    "GTK_A11Y": "none",
    "GSETTINGS_BACKEND": "memory",
    "ADW_DISABLE_PORTAL": "1",
    "GDK_DEBUG": "no-portals",
    # It would parse the system's table of composed characters in each run.
    "GTK_IM_MODULE": "gtk-im-context-none",
}

# setpriv ends it with the tests, even when a warning aborted them.
_server = subprocess.Popen(
    ["setpriv", "--pdeathsig", "TERM", "gtk4-broadwayd"]
    + ["--unixsocket", str(_runtime / "http"), f":{_DISPLAY}"],
    stdout=subprocess.DEVNULL,
)
_socket = _runtime / f"broadway{_DISPLAY + 1}.socket"
_deadline = time.monotonic() + 10
while not _socket.exists():
    if _server.poll() is not None or time.monotonic() > _deadline:
        raise RuntimeError("gtk4-broadwayd did not start")
    time.sleep(0.005)

for namespace, version in (("Gdk", "4.0"), ("Gtk", "4.0"), ("Adw", "1")):
    gi.require_version(namespace, version)


@pytest.fixture(autouse=True)
def _no_toolkit_warning(capfd):
    """A warning of GTK, Adwaita or GLib is a defect of the interface. GDK's are
    about the Broadway display."""
    yield
    said = [
        line
        for line in capfd.readouterr().err.splitlines()
        if re.search(r"-(WARNING|CRITICAL) \*\*:", line) and "Gdk-" not in line
    ]
    assert not said, "\n".join(said)
