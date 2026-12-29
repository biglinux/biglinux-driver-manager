"""The dialog over a package operation."""

import unittest

from gi.repository import Gtk
from screen import WindowTest, buttons, settle, shown, texts
from ui import progress_dialog
from ui.progress_dialog import line_tag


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


class TestProgressDialog(WindowTest):
    def setUp(self):
        super().setUp()
        self.open()
        self.progress = self.win.progress_dialog
        self.progress.show_progress("Installing linux612")
        settle()

    def output(self) -> Gtk.TextBuffer:
        return self.progress._output.get_buffer()

    def written(self) -> str:
        settle()
        buffer = self.output()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def details(self) -> Gtk.Expander:
        [found] = [w for w in shown(self.progress) if isinstance(w, Gtk.Expander)]
        return found

    def test_cannot_be_closed_while_it_runs(self):
        self.assertIn("Installing linux612", texts(self.progress))
        self.assertEqual(buttons(self.progress, "Close"), [])
        self.progress.close()
        settle()
        self.assertIs(self.dialog(), self.progress)
        # Without a focus inside, Escape reached the window behind it.
        self.assertTrue(self.win.get_focus().is_ancestor(self.progress))

    def test_the_result_replaces_the_progress(self):
        for show, opened in (
            (self.progress.show_success, False),
            # A failure opens the details to show why.
            (self.progress.show_error, True),
        ):
            with self.subTest(opened=opened):
                self.progress.show_progress("Installing linux612")
                show("The result")
                settle()
                self.assertIn("The result", texts(self.progress))
                self.assertNotIn("Installing linux612", texts(self.progress))
                self.assertEqual(self.details().get_expanded(), opened)
                [close] = buttons(self.progress, "Close")
                self.assertIs(self.win.get_focus(), close)
                self.answer("Close")
                self.assertIsNone(self.dialog())

    def test_shows_all_of_what_it_says(self):
        """A dialog keeps the height it opened with unless told to change it."""
        content = self.progress.get_child()

        def hidden() -> int:
            settle()
            width, height = content.get_width(), content.get_height()
            return content.measure(Gtk.Orientation.VERTICAL, width).natural - height

        self.assertEqual(hidden(), 0)
        self.details().set_expanded(True)
        self.assertEqual(hidden(), 0)
        self.progress.set_status("Continue in the Pamac window. " * 5)
        self.assertEqual(hidden(), 0)
        self.progress.show_error("The result\n\nThe reason")
        self.assertEqual(hidden(), 0)

    def test_the_status_changes_while_it_runs(self):
        self.progress.set_status("Continue in the Pamac window")
        settle()
        self.assertIn("Continue in the Pamac window", texts(self.progress))

    def test_the_output_is_plain_text_in_color(self):
        self.progress.append_terminal_output("\x1b[1;31merror:\x1b[0m disk full")
        self.assertEqual(self.written(), "error: disk full\n")
        [tag] = self.output().get_start_iter().get_tags()
        self.assertEqual(tag.get_property("name"), "error")

    def test_a_long_output_keeps_its_end(self):
        lines = progress_dialog._MAX_LINES + 100
        for number in range(lines):
            self.progress.append_terminal_output(f"line {number}")
        written = self.written()
        self.assertTrue(written.endswith(f"line {lines - 1}\n"))
        self.assertLessEqual(
            self.output().get_line_count(), progress_dialog._MAX_LINES + 1
        )
