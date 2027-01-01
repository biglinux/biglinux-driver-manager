"""The application: its command line, its actions and what it remembers of the
window."""

import json
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.constants import (
    APP_AUTHOR,
    APP_ID,
    APP_NAME,
    APP_VERSION,
    APP_WEBSITE,
    SETTINGS_FILE,
)
from core.logging_config import get_logger, init_app_logging
from core.system_files import write_atomically
from gi.repository import Adw, Gio, GLib, Gtk

from ui.i18n import _
from ui.styles import load_styles
from ui.window import MainWindow

_logger = get_logger("Application")


# Of the first window.
_SETTINGS = {"window_width": 1280, "window_height": 720, "window_maximized": False}


def _read_settings() -> dict:
    """What the last window left, the first one's when the file holds anything
    else."""
    try:
        text = Path(SETTINGS_FILE).read_text(encoding="utf-8")
        settings = _SETTINGS | json.loads(text)
        for name, first in _SETTINGS.items():
            if type(settings[name]) is not type(first):
                raise ValueError(f"{name} is {settings[name]!r}")
    except FileNotFoundError:
        return _SETTINGS
    except (OSError, ValueError, TypeError) as error:
        _logger.error("Settings not read: %s", error)
        return _SETTINGS
    return settings


class Application(Adw.Application):
    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        )
        init_app_logging()
        for name, text, value in (
            (
                "install",
                _("Open the page of a driver package and offer to install it"),
                "PACKAGE",
            ),
            ("page", _("Open on a page, such as video, wifi or kernel"), "PAGE"),
        ):
            self.add_main_option(
                name, 0, GLib.OptionFlags.NONE, GLib.OptionArg.STRING, text, value
            )
        self.connect("startup", self._on_startup)
        self.connect("activate", self._on_activate)
        self.connect("command-line", self._on_command_line)

    def _on_startup(self, _app: Adw.Application) -> None:
        load_styles()
        for name, run, key in (
            ("quit", self._close_window, "<Control>q"),
            ("about", self._show_about, "F1"),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _none, run=run: run())
            self.add_action(action)
            self.set_accels_for_action(f"app.{name}", [key])

    def _close_window(self) -> None:
        """An operation in progress refuses it, and the window's size is kept."""
        self.get_active_window().close()

    def _on_activate(self, _app: Adw.Application) -> None:
        # A second launch reuses the running instance: only raise its window.
        window = self.get_active_window()
        if window is None:
            settings = _read_settings()
            window = MainWindow(application=self)
            window.set_default_size(settings["window_width"], settings["window_height"])
            if settings["window_maximized"]:
                window.maximize()
            window.connect("close-request", self._on_window_close)
        window.present()

    def _on_command_line(
        self, _app: Adw.Application, command_line: Gio.ApplicationCommandLine
    ) -> int:
        """A launch, the first or a later one, with its options."""
        self.activate()
        options = command_line.get_options_dict().end().unpack()
        window = self.get_active_window()
        if page := options.get("page"):
            window.open_page(page)
        if package := options.get("install"):
            window.request_install(package)
        return 0

    def _on_window_close(self, window: MainWindow) -> bool:
        """Keep the window's size, the one from before when it is maximized."""
        settings = _read_settings() | {"window_maximized": window.is_maximized()}
        if not window.is_maximized():
            settings["window_width"] = window.get_width()
            settings["window_height"] = window.get_height()
        try:
            write_atomically(Path(SETTINGS_FILE), json.dumps(settings, indent=2), 0o600)
        except OSError as error:
            _logger.error("Settings not saved: %s", error)
        return False

    def _show_about(self) -> None:
        Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon="big-driver-manager",
            version=APP_VERSION,
            developer_name=APP_AUTHOR,
            website=APP_WEBSITE,
            issue_url=f"{APP_WEBSITE}/issues",
            license_type=Gtk.License.GPL_3_0,
        ).present(self.get_active_window())
