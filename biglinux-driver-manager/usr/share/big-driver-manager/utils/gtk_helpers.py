"""Shared GTK4 helpers used across UI modules."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk


def clear_box(box: Gtk.Box) -> None:
    """Remove every child widget from a :class:`Gtk.Box`."""
    child = box.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        box.remove(child)
        child = nxt
