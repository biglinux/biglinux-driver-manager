"""The small windows started at login and by the hotplug notice: running one,
and going on to the Driver Manager from it."""

import subprocess
import sys
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.constants import APP_ID
from gi.repository import Adw, Gio, Gtk

from ui.styles import load_styles


def run_window(build: Callable[[Adw.Application], Gtk.Window]) -> None:
    """Show the window *build* makes until it is closed."""
    # The main program's ID, so that the dock shows its icon.
    app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("startup", lambda _app: load_styles())
    app.connect("activate", lambda app: build(app).present())
    app.run([])


def open_driver_manager(window: Gtk.Window, *arguments: str) -> None:
    """Start big-driver-manager from *window*, in a unit of its own: what the
    window's unit started ends with it."""
    command = ["systemd-run", "--user", "--quiet", "--collect"]
    # Without the token the compositor opens the new window behind the others.
    context = window.get_display().get_app_launch_context()
    if token := context.get_startup_notify_id(None, []):
        command.append(f"--setenv=XDG_ACTIVATION_TOKEN={token}")
    try:
        subprocess.run(
            [*command, "big-driver-manager", *arguments], timeout=10, check=True
        )
    except (OSError, subprocess.SubprocessError) as error:
        # The window closes: stderr reaches the journal.
        print(f"Driver Manager not started: {error}", file=sys.stderr)
