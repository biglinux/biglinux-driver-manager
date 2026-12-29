"""Shared GTK4 helpers used across UI modules."""

from __future__ import annotations

from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk

_ILLUSTRATIONS = Path(__file__).resolve().parent.parent / "assets" / "illustrations"


def clear_box(box: Gtk.Box) -> None:
    """Remove every child widget from a :class:`Gtk.Box`."""
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt


def illustration(filename: str, pixel_size: int) -> Gtk.Image:
    """The drawing *filename* of assets/illustrations."""
    path = str(_ILLUSTRATIONS / filename)
    image = Gtk.Image.new_from_file(path)  # noqa: TID251 - owner
    image.set_pixel_size(pixel_size)
    return image
