"""
Big Driver Manager - Application Class

This module defines the main application class for the Big Driver Manager.
"""

import json
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.constants import APP_ID, APP_NAME, SETTINGS_FILE
from core.logging_config import get_logger, init_app_logging
from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from utils.i18n import _
from utils.state_file import replace_file
from utils.style_manager import load_styles
from utils.ui_constants import WINDOW_DEFAULT_HEIGHT, WINDOW_DEFAULT_WIDTH

from ui.window import KernelManagerWindow


class SettingsManager:
    """The window's size and state, kept from one launch to the next."""

    def __init__(self) -> None:
        self._logger = get_logger("SettingsManager")
        self._settings = self._load_settings()

    def _load_settings(self) -> dict:
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as handle:
                settings = json.load(handle)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as error:
            self._logger.error("Settings not read: %s", error)
            return {}
        if not isinstance(settings, dict):
            self._logger.error("Settings not read: %s holds no object", SETTINGS_FILE)
            return {}
        return settings

    def get(self, key: str, default=None):
        """Get a setting value."""
        return self._settings.get(key, default)

    def update(self, **values) -> None:
        """Store *values* and save them in one write."""
        self._settings.update(values)
        try:
            replace_file(SETTINGS_FILE, json.dumps(self._settings, indent=2))
        except OSError as error:
            self._logger.error("Settings not saved: %s", error)


class KernelManagerApplication(Adw.Application):
    """Main application class for Big Driver Manager."""

    def __init__(self):
        """Initialize the application."""
        super().__init__(
            application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE
        )
        self.connect("startup", self._on_startup)
        self.connect("activate", self.on_activate)
        self.connect("command-line", self._on_command_line)
        self.add_main_option(
            "install",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            _("Open the page of a driver package and offer to install it"),
            "PACKAGE",
        )
        self.add_main_option(
            "page",
            0,
            GLib.OptionFlags.NONE,
            GLib.OptionArg.STRING,
            _("Open on a page, such as video, wifi or kernel"),
            "PAGE",
        )

        # Initialize logging
        self._logger = init_app_logging()
        self._logger.info(f"Starting {APP_NAME}")

        # Initialize settings manager
        self.settings_manager = SettingsManager()

    def _on_startup(self, _app) -> None:
        load_styles()
        icons = Path(__file__).resolve().parent.parent / "assets" / "icons"
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(
            str(icons)
        )

    def on_activate(self, app) -> None:
        """
        Callback for the application activation.

        Args:
            app: The application instance.
        """
        self._logger.info("Application activated")

        # A second launch reuses the running instance: just raise the window
        existing = self.get_active_window()
        if existing is not None:
            existing.present()
            return

        # Register keyboard shortcuts
        self.set_accels_for_action("app.quit", ["<Control>q"])
        self.set_accels_for_action("app.about", ["F1"])

        # Quit action
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", lambda *_: self.quit())
        self.add_action(quit_action)

        # Restore window size from settings
        sm = self.settings_manager
        width = sm.get("window_width", WINDOW_DEFAULT_WIDTH)
        height = sm.get("window_height", WINDOW_DEFAULT_HEIGHT)

        win = KernelManagerWindow(application=app)
        win.set_default_size(width, height)
        if sm.get("window_maximized", False):
            win.maximize()

        win.connect("close-request", self._on_window_close)
        win.present()

    def _on_command_line(self, _app, command_line: Gio.ApplicationCommandLine) -> int:
        """Handle a launch (first or remote) with its options."""
        self.activate()
        options = command_line.get_options_dict().end().unpack()
        package = options.get("install")
        page = options.get("page")
        window = self.get_active_window()
        if page and window is not None and hasattr(window, "open_page"):
            window.open_page(page)
        if package and window is not None and hasattr(window, "request_install"):
            window.request_install(package)
        return 0

    def _on_window_close(self, window) -> bool:
        """Persist window geometry before closing."""
        values = {"window_maximized": window.is_maximized()}
        if not values["window_maximized"]:
            values["window_width"] = window.get_width()
            values["window_height"] = window.get_height()
        self.settings_manager.update(**values)
        return False  # allow close to proceed
