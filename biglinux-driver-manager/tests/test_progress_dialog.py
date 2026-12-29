"""The dialog that follows a package operation."""

import unittest

from gi.repository import Gtk
from ui import progress_dialog
from ui.progress_dialog import ProgressDialog, line_tag


class TestLineTag(unittest.TestCase):
    def test_lines_are_colored_by_what_they_say(self):
        for line, tag in (
            ("✖ Removing the NVIDIA driver", "error"),
            ("error: target not found: x", "error"),
            ("==> ERROR: A failure occurred in build().", "error"),
            ("✔ Graphics drivers ready.", "success"),
            ("Transaction completed successfully.", "success"),
            ("⚠ No Wayland support", "warning"),
            ("warning: signature is invalid", "warning"),
            ("resolving dependencies...", "info"),
            (":: Processing package changes...", "dim"),
            ("no errors found", None),
            ("error message handling implemented", None),
            ("random output line", None),
        ):
            with self.subTest(line):
                self.assertEqual(line_tag(line), tag)


class TestProgressDialog(unittest.TestCase):
    def setUp(self):
        self.window = Gtk.Window()
        self.dialog = ProgressDialog(self.window)
        self.dialog.show_progress("Installing linux612")

    def test_cannot_be_closed_while_it_runs(self):
        dialog = self.dialog
        self.assertEqual(dialog._title_label.get_text(), "Installing linux612")
        self.assertFalse(dialog._can_close)
        self.assertFalse(dialog._close_btn.get_visible())
        # Without a focus inside, Escape reached the window behind it.
        self.assertIs(dialog.get_focus(), dialog._terminal_expander)

    def test_the_result_replaces_the_progress(self):
        for show, icon, details in (
            (self.dialog.show_success, "success", False),
            # A failure opens the details to show why.
            (self.dialog.show_error, "error", True),
        ):
            dialog = self.dialog
            with self.subTest(icon):
                dialog.show_progress("Installing")
                show("Result")
                self.assertEqual(dialog._icon_stack.get_visible_child_name(), icon)
                self.assertEqual(dialog._status_label.get_text(), "Result")
                self.assertFalse(dialog._title_label.get_visible())
                self.assertEqual(dialog._terminal_expander.get_expanded(), details)
                self.assertTrue(dialog._can_close)
                self.assertIs(dialog.get_focus(), dialog._close_btn)
        self.dialog.show_progress("Removing")
        self.assertTrue(self.dialog._title_label.get_visible())
        # The dialog is named by the operation, not by the last result.
        self.assertEqual(self.dialog._accessible[0][1], "Removing")

    def test_the_output_is_plain_text_in_color(self):
        self.dialog.append_terminal_output("\x1b[1;31merror:\x1b[0m disk full")
        buffer = self.dialog._terminal_buffer
        self.assertEqual(buffer.text, "error: disk full\n")
        self.assertEqual(buffer.tagged, [("error: disk full\n", "error")])

    def test_a_long_output_keeps_its_end(self):
        lines = progress_dialog._MAX_LINES + 100
        for number in range(lines):
            self.dialog.append_terminal_output(f"line {number}")
        buffer = self.dialog._terminal_buffer
        self.assertLessEqual(buffer.get_line_count(), progress_dialog._MAX_LINES + 1)
        self.assertTrue(buffer.text.endswith(f"line {lines - 1}\n"))

    def test_the_status_changes_while_it_runs(self):
        self.dialog.set_status("Continue in the Pamac window")
        self.assertEqual(
            self.dialog._status_label.get_text(), "Continue in the Pamac window"
        )
