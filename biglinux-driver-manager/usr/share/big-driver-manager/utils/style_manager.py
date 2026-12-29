"""The program's own stylesheet."""

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gtk


def load_styles() -> None:
    """Style every window; called once GTK has started."""
    assets = Path(__file__).resolve().parent.parent / "assets"
    provider = Gtk.CssProvider()
    provider.load_from_path(str(assets / "css" / "style.css"))
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
