"""The dialog over a package operation.

Pamac's window does the work and shows its progress. This dialog says where to
continue, keeps the command output for who asks and reports the result. Nothing
in it can cancel a running operation.
"""

import re

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk

from ui.i18n import _
from ui.widgets import SUGGESTED, padded_box

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[a-zA-Z]")
_MAX_LINES = 2000
# How the lines of big-driver-manager-cli and, on live media, of pacman are
# colored. A pattern takes whole words: "no errors found" is no error.
_LINE_TAGS = [
    (re.compile(pattern, re.IGNORECASE), tag)
    for pattern, tag in (
        (r"^✖|\berror:|\bfailed\b", "error"),
        (r"^✔|\bcompleted successfully\b", "success"),
        (r"^⚠|\bwarning:", "warning"),
        (r"^(starting|resolving|looking|checking)\b", "info"),
        (r"^(package\b|total\b|::)", "dim"),
    )
]

# On the light and on the dark theme: libadwaita's colors for text.
_TAG_COLORS = {
    "error": ("#c30000", "#ff938c"),
    "success": ("#007c3d", "#78e9ab"),
    "warning": ("#905400", "#ffc252"),
    "info": ("#0461be", "#81d0ff"),
    "dim": ("#5e5c64", "#c0bfbc"),
}


def line_tag(line: str) -> str | None:
    """The color a line of output gets, None for the text's own."""
    line = line.strip()
    return next((tag for pattern, tag in _LINE_TAGS if pattern.search(line)), None)


class ProgressDialog(Adw.Dialog):
    def __init__(self, parent: Gtk.Widget) -> None:
        super().__init__(content_width=550, can_close=False)
        self._parent = parent

        content = padded_box(spacing=16, sides=24, ends=20)
        self._state = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE)
        spinner = Adw.Spinner(width_request=32, height_request=32)
        self._state.add_named(spinner, "running")
        for name, icon, style in (
            ("success", "emblem-ok-symbolic", "success"),
            ("error", "dialog-error-symbolic", "error"),
        ):
            image = Gtk.Image(icon_name=icon, pixel_size=32, css_classes=(style,))
            self._state.add_named(image, name)
        self._title = Gtk.Label(wrap=True, css_classes=("title-2",))
        header = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        header.append(self._state)
        header.append(self._title)
        content.append(header)

        # An alert is read aloud whenever its text changes.
        self._status = Gtk.Label(
            accessible_role=Gtk.AccessibleRole.ALERT,
            wrap=True,
            max_width_chars=50,
            justify=Gtk.Justification.CENTER,
            css_classes=("dim-label",),
        )
        content.append(self._status)

        self._output = Gtk.TextView(
            editable=False, cursor_visible=False, monospace=True
        )
        self._output.add_css_class("terminal")
        self._output.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Terminal output")]
        )
        self._details = Gtk.Expander(
            label=_("Technical details"),
            child=Gtk.ScrolledWindow(
                min_content_height=200, max_content_height=280, child=self._output
            ),
        )
        self._details.connect("notify::expanded", self._fit_height)
        content.append(self._details)

        self._close = Gtk.Button(
            label=_("Close"), halign=Gtk.Align.CENTER, css_classes=("pill", SUGGESTED)
        )
        self._close.connect("clicked", lambda _button: self.close())
        content.append(self._close)

        self.set_child(
            Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                propagate_natural_height=True,
                child=content,
            )
        )

    def _fit_height(self, *_args) -> None:
        """A dialog keeps the height it opened with until told to measure."""
        self.set_content_height(-1)

    def _take_focus(self) -> None:
        """Without a focus here, Escape reaches the window behind."""
        control = self._close if self._close.get_visible() else self._details
        control.grab_focus()

    def _on_first_frame(self, *_args) -> bool:
        # An operation can end before the dialog is laid out, when no control
        # in it takes the focus.
        GLib.idle_add(self._take_focus)
        return GLib.SOURCE_REMOVE

    def _color_output(self) -> None:
        """Text tags take no theme colors: follow the theme at each opening."""
        dark = Adw.StyleManager.get_default().get_dark()
        buffer = self._output.get_buffer()
        for name, colors in _TAG_COLORS.items():
            tag = buffer.get_tag_table().lookup(name) or buffer.create_tag(name)
            tag.set_property("foreground", colors[dark])

    def show_progress(self, title: str) -> None:
        self.set_can_close(False)
        self._title.set_text(title)
        self._title.set_visible(True)
        # The previous result's message named the dialog until now.
        self.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self._status.set_text(_("Please wait..."))
        self._output.get_buffer().set_text("")
        self._color_output()
        self._details.set_expanded(False)
        self._close.set_visible(False)
        self._state.set_visible_child_name("running")
        self._fit_height()
        self.present(self._parent)
        self.add_tick_callback(self._on_first_frame)

    def set_status(self, text: str) -> None:
        """What the operation is doing now; callable from any thread."""
        GLib.idle_add(self._show_status, text)

    def _show_status(self, text: str) -> None:
        self._status.set_text(text)
        self._fit_height()

    def append_terminal_output(self, text: str) -> None:
        """Callable from any thread."""
        GLib.idle_add(self._append_line, _ANSI_RE.sub("", text).rstrip("\n") + "\n")

    def _append_line(self, line: str) -> bool:
        buffer = self._output.get_buffer()
        excess = buffer.get_line_count() - _MAX_LINES
        if excess > 0:
            # A quarter more than needed, so that not every line trims.
            _found, trimmed = buffer.get_iter_at_line(excess + _MAX_LINES // 4)
            buffer.delete(buffer.get_start_iter(), trimmed)
        if tag := line_tag(line):
            buffer.insert_with_tags_by_name(buffer.get_end_iter(), line, tag)
        else:
            buffer.insert(buffer.get_end_iter(), line)
        scroll = self._output.get_vadjustment()
        scroll.set_value(scroll.get_upper() - scroll.get_page_size())
        return GLib.SOURCE_REMOVE

    def show_success(self, message: str) -> None:
        self._show_result("success", message)

    def show_error(self, message: str) -> None:
        self._details.set_expanded(True)
        self._show_result("error", message)

    def _show_result(self, state: str, message: str) -> None:
        self.set_can_close(True)
        self._state.set_visible_child_name(state)
        # The title says what is being done, the message what was.
        self._title.set_visible(False)
        self._status.set_text(message)
        self.update_property([Gtk.AccessibleProperty.LABEL], [message])
        self._close.set_visible(True)
        self._fit_height()
        self._take_focus()
