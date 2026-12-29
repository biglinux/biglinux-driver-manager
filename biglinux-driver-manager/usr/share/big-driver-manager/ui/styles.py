"""The program's own stylesheet and icons."""

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk

_ASSETS = Path(__file__).resolve().parent.parent / "assets"


def load_styles() -> None:
    """For every window; called once GTK has started."""
    display = Gdk.Display.get_default()
    provider = Gtk.CssProvider()
    provider.load_from_path(str(_ASSETS / "style.css"))
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    Gtk.IconTheme.get_for_display(display).add_search_path(str(_ASSETS / "icons"))
