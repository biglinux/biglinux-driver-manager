"""
Big Driver Manager - Progress Dialog

Modal Adw.Dialog that follows a package operation: Pamac's window does the
work and shows its progress, this one says where to continue, shows the
command output on request and reports the result. Nothing here can cancel a
running operation.
"""

import re

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk
from utils.i18n import _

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
    """Modal progress dialog for package operations."""

    def __init__(self, parent_window: Gtk.Widget) -> None:
        super().__init__()
        self._parent_window = parent_window

        self.set_title("")
        self.set_content_width(550)
        self.set_content_height(-1)
        self.set_can_close(False)
        self._build_ui()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        toolbar_view = Adw.ToolbarView()

        header = Adw.HeaderBar()
        header.set_show_end_title_buttons(False)
        header.set_show_start_title_buttons(False)
        toolbar_view.add_top_bar(header)

        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        content.set_margin_start(24)
        content.set_margin_end(24)
        content.set_margin_top(16)
        content.set_margin_bottom(24)

        # Icon + title row
        header_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        header_row.set_halign(Gtk.Align.CENTER)

        self._icon_stack = Gtk.Stack()
        self._icon_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._icon_stack.set_transition_duration(300)

        self._spinner = Gtk.Spinner()
        self._spinner.set_size_request(32, 32)
        self._spinner.set_tooltip_text(_("Operation in progress"))
        self._spinner.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Operation in progress")],
        )
        self._icon_stack.add_named(self._spinner, "spinner")

        ok_icon = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
        ok_icon.set_pixel_size(32)
        ok_icon.add_css_class("success-icon")
        self._icon_stack.add_named(ok_icon, "success")

        err_icon = Gtk.Image.new_from_icon_name("dialog-error-symbolic")
        err_icon.set_pixel_size(32)
        err_icon.add_css_class("error-icon")
        self._icon_stack.add_named(err_icon, "error")

        header_row.append(self._icon_stack)

        self._title_label = Gtk.Label()
        self._title_label.add_css_class("title-2")
        self._title_label.set_halign(Gtk.Align.START)
        header_row.append(self._title_label)
        content.append(header_row)

        # Status message (ALERT role for screen reader announcements)
        self._status_label = Gtk.Label(accessible_role=Gtk.AccessibleRole.ALERT)
        self._status_label.add_css_class("dim-label")
        self._status_label.set_halign(Gtk.Align.CENTER)
        self._status_label.set_wrap(True)
        self._status_label.set_max_width_chars(50)
        content.append(self._status_label)

        # Terminal (hidden by default inside expander)
        self._terminal_expander = Gtk.Expander()
        self._terminal_expander.set_label(_("Technical details"))
        self._terminal_expander.set_expanded(False)

        term_scroll = Gtk.ScrolledWindow()
        term_scroll.set_min_content_height(200)
        term_scroll.set_max_content_height(280)
        term_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self._terminal_view = Gtk.TextView()
        self._terminal_view.set_editable(False)
        self._terminal_view.set_cursor_visible(False)
        self._terminal_view.set_monospace(True)
        self._terminal_view.add_css_class("terminal")
        self._terminal_view.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Terminal output")]
        )
        self._terminal_buffer = self._terminal_view.get_buffer()

        term_scroll.set_child(self._terminal_view)
        self._terminal_expander.set_child(term_scroll)
        content.append(self._terminal_expander)

        # Button box
        self._button_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self._button_box.set_halign(Gtk.Align.CENTER)
        self._button_box.set_margin_top(8)

        self._close_btn = Gtk.Button(label=_("Close"))
        self._close_btn.add_css_class("suggested-action")
        self._close_btn.add_css_class("pill")
        self._close_btn.connect("clicked", lambda _: self.hide_dialog())
        self._close_btn.set_visible(False)
        self._button_box.append(self._close_btn)

        content.append(self._button_box)
        toolbar_view.set_content(content)
        self.set_child(toolbar_view)

    def _color_output(self) -> None:
        """Text tags take no theme colors: follow the theme at each opening."""
        dark = Adw.StyleManager.get_default().get_dark()
        table = self._terminal_buffer.get_tag_table()
        for name, colors in _TAG_COLORS.items():
            tag = table.lookup(name) or self._terminal_buffer.create_tag(name)
            tag.set_property("foreground", colors[dark])

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def show_progress(self, title: str, initial_message: str = "") -> None:
        """Present the dialog in progress state."""
        self.set_can_close(False)

        self._title_label.set_text(title)
        self._title_label.set_visible(True)
        # The previous result's message named the dialog until now.
        self.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self._status_label.set_text(initial_message or _("Please wait..."))
        self._terminal_buffer.set_text("", 0)
        self._color_output()
        self._terminal_expander.set_expanded(False)
        self._close_btn.set_visible(False)

        self._icon_stack.set_visible_child_name("spinner")
        self._spinner.start()

        self.present(self._parent_window)
        # Nothing else takes focus while it runs: without a focus here, Escape
        # reaches the window behind the modal dialog.
        self.set_focus(self._terminal_expander)

    def set_status(self, text: str) -> None:
        """Show what the operation is doing now; callable from any thread."""
        GLib.idle_add(self._status_label.set_text, text)

    def append_terminal_output(self, text: str) -> None:
        """Append text to the terminal output area."""
        if not text:
            return
        text = _ANSI_RE.sub("", text)
        if not text.endswith("\n"):
            text += "\n"
        GLib.idle_add(self._append_terminal_idle, text)

    def _append_terminal_idle(self, text: str) -> bool:
        buffer = self._terminal_buffer
        excess = buffer.get_line_count() - _MAX_LINES
        if excess > 0:
            # A quarter more than needed, so that not every line trims.
            _found, trimmed = buffer.get_iter_at_line(excess + _MAX_LINES // 4)
            buffer.delete(buffer.get_start_iter(), trimmed)

        tag = line_tag(text)
        if tag:
            buffer.insert_with_tags_by_name(buffer.get_end_iter(), text, tag)
        else:
            buffer.insert(buffer.get_end_iter(), text)

        scroll = self._terminal_view.get_vadjustment()
        scroll.set_value(scroll.get_upper() - scroll.get_page_size())
        return GLib.SOURCE_REMOVE

    def show_success(self, message: str) -> None:
        GLib.idle_add(self._show_result_idle, True, message)

    def show_error(self, message: str) -> None:
        GLib.idle_add(self._show_result_idle, False, message)

    def _show_result_idle(self, success: bool, message: str) -> bool:
        self._spinner.stop()
        self.set_can_close(True)

        if success:
            self._icon_stack.set_visible_child_name("success")
        else:
            self._icon_stack.set_visible_child_name("error")
            # Auto-expand terminal on error so user can see what went wrong
            self._terminal_expander.set_expanded(True)

        # The title says what is being done, the message what was.
        self._title_label.set_visible(False)
        self._status_label.set_text(message)

        # Announce for screen readers
        self.update_property([Gtk.AccessibleProperty.LABEL], [message])

        self._close_btn.set_visible(True)
        self.set_focus(self._close_btn)
        return False

    def hide_dialog(self) -> None:
        """Close the dialog."""
        self._spinner.stop()
        self.set_can_close(True)
        self.close()
