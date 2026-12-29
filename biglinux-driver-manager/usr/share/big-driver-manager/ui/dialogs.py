"""The questions and messages every page shows the same way."""

from collections.abc import Callable, Iterable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk

from ui.i18n import _


def present_message(parent: Gtk.Widget, heading: str, body: str) -> None:
    """Tell the person something that needs no decision."""
    dialog = Adw.AlertDialog(  # noqa: TID251 - owner
        heading=heading, body=body, default_response="ok", close_response="ok"
    )
    dialog.add_response("ok", _("OK"))
    dialog.present(parent)


def present_confirmation(
    parent: Gtk.Widget,
    heading: str,
    body: str,
    action: str,
    on_confirm: Callable[[], None],
    *,
    destructive: bool = False,
    use_markup: bool = False,
    packages: Iterable[str] = (),
) -> None:
    """Ask before *action*, a button's label: *on_confirm* runs only when it is
    chosen. Cancel is the default, and what closing the dialog means.
    *packages* are listed under the question."""
    dialog = Adw.AlertDialog(  # noqa: TID251 - owner
        heading=heading, body=body, body_use_markup=use_markup
    )
    if names := "\n".join(packages):
        dialog.set_extra_child(Gtk.Label(label=names, xalign=0, margin_start=12))
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("confirm", action)
    dialog.set_response_appearance(
        "confirm",
        Adw.ResponseAppearance.DESTRUCTIVE
        if destructive
        else Adw.ResponseAppearance.SUGGESTED,
    )
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response::confirm", lambda *_args: on_confirm())
    dialog.present(parent)
