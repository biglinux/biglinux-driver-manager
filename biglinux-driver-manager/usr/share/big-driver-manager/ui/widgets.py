"""The pieces the pages are drawn with."""

from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk, Pango

from ui.i18n import _

ICON_SIZE_HEADER = 40
ICON_SIZE_ROW = 32
ICON_SIZE_ALERT = 24

SUGGESTED = "suggested-action"
DESTRUCTIVE = "destructive-action"

# With large text, one Dutch or Hungarian word is wider than half the window.
_LONG_WORDS = Pango.WrapMode.WORD_CHAR

_ILLUSTRATIONS = Path(__file__).resolve().parent.parent / "assets" / "illustrations"


def clear_box(box: Gtk.Box) -> None:
    root = box.get_root()
    focus = root.get_focus() if root else None
    if focus is not None and focus.is_ancestor(box):
        # GTK would hand it to the page's first control and scroll there.
        root.set_focus(None)
    while child := box.get_first_child():
        box.remove(child)


def illustration(filename: str, size: int) -> Gtk.Image:
    """The drawing *filename* of assets/illustrations."""
    path = str(_ILLUSTRATIONS / filename)
    image = Gtk.Image.new_from_file(path)  # noqa: TID251 - owner
    image.set_pixel_size(size)
    return image


def theme_icon(name: str, size: int, *css_classes: str) -> Gtk.Image:
    """An icon that only decorates the text beside it."""
    return Gtk.Image(
        icon_name=name,
        pixel_size=size,
        css_classes=css_classes,
        accessible_role=Gtk.AccessibleRole.PRESENTATION,
    )


def padded_box(spacing: int, sides: int, ends: int) -> Gtk.Box:
    return Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=spacing,
        margin_start=sides,
        margin_end=sides,
        margin_top=ends,
        margin_bottom=ends,
    )


def heading(text: str, *css_classes: str) -> Gtk.Label:
    """A title that a screen reader finds when it moves by headings."""
    return Gtk.Label(
        label=text,
        xalign=0,
        wrap=True,
        wrap_mode=_LONG_WORDS,
        css_classes=css_classes,
        accessible_role=Gtk.AccessibleRole.HEADING,
    )


def note(text: str, *css_classes: str) -> Gtk.Label:
    """Secondary text, in as many lines as it takes."""
    return Gtk.Label(
        label=text,
        xalign=0,
        wrap=True,
        wrap_mode=_LONG_WORDS,
        css_classes=("dim-label", *css_classes),
    )


def action_button(
    label: str, tooltip: str, on_clicked: Callable, *args, style: str = SUGGESTED
) -> Gtk.Button:
    """A button at the end of a row. The rows share its label: the tooltip,
    which a screen reader reads as its description, names what it acts on."""
    button = Gtk.Button(label=label, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    if style:
        button.add_css_class(style)
    button.connect("clicked", on_clicked, *args)
    return button


def badge(text: str, style: str) -> Gtk.Label:
    return Gtk.Label(
        label=text, valign=Gtk.Align.CENTER, css_classes=("caption", "badge", style)
    )


def package_row(
    icon: Gtk.Image, title: str | Gtk.Widget, subtitle: str = ""
) -> Gtk.Box:
    """A row naming a package or device beside its icon; the caller appends
    the badges and buttons that end it."""
    row = Gtk.Box(spacing=10, css_classes=("package-row",))
    row.append(icon)
    text = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=2,
        hexpand=True,
        valign=Gtk.Align.CENTER,
    )
    if isinstance(title, str):
        title = Gtk.Label(label=title, xalign=0, wrap=True)
    text.append(title)
    if subtitle:
        text.append(note(subtitle, "caption"))
    row.append(text)
    return row


def section_card(
    icon: Gtk.Image,
    title: str,
    description: str = "",
    edge: str = "",
    status: Gtk.Widget | None = None,
) -> tuple[Gtk.Box, Gtk.Box]:
    """A titled card, *status* at the end of its header, and the box inside it
    that takes the rows. *edge* is the CSS class that colors its left edge."""
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=("card",))
    if edge:
        card.add_css_class("section-card")
        card.add_css_class(edge)
    content = padded_box(spacing=8, sides=16, ends=16)
    card.append(content)

    header = Gtk.Box(spacing=10)
    header.append(icon)
    label = heading(title, "title-4")
    label.set_hexpand(True)
    header.append(label)
    if status is not None:
        header.append(status)
    content.append(header)
    if description:
        content.append(note(description))
    return card, content


def alert_card(
    message: str,
    details: str = "",
    button: Gtk.Button | None = None,
    *,
    info: bool = False,
) -> Gtk.Box:
    """A warning, or with *info* a notice, and what *button* does about it."""
    card = Gtk.Box(spacing=12, css_classes=("alert-card",))
    icon = Gtk.Image(
        icon_name="dialog-information-symbolic" if info else "dialog-warning-symbolic",
        pixel_size=ICON_SIZE_ALERT,
    )
    icon.add_css_class("accent" if info else "warning")
    icon.update_property(
        [Gtk.AccessibleProperty.LABEL], [_("Information") if info else _("Warning")]
    )
    if info:
        card.add_css_class("info")
    card.append(icon)

    text = Gtk.Box(
        orientation=Gtk.Orientation.VERTICAL,
        spacing=2,
        hexpand=True,
        valign=Gtk.Align.CENTER,
    )
    label = Gtk.Label(label=message, xalign=0, wrap=True)
    text.append(label)
    if details:
        text.append(note(details, "caption"))
    card.append(text)
    if button is not None:
        button.set_valign(Gtk.Align.CENTER)
        # Several cards can end in a button of the same name.
        button.update_relation(
            [Gtk.AccessibleRelation.DESCRIBED_BY],
            [Gtk.AccessibleList.new_from_list([label])],
        )
        card.append(button)
    return card
