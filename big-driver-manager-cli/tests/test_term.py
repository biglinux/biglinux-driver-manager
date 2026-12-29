"""core.term: styles, tables and a reader that left."""

import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from core import term


class TestTerm(unittest.TestCase):
    def test_work_goes_on_when_the_reader_is_gone(self):
        """Guards: recovery: an interface that closed must not stop a set-up
        halfway through its system files."""
        read_end, write_end = os.pipe()
        os.close(read_end)
        with open(write_end, "w", encoding="utf-8") as output, redirect_stdout(output):
            term.show("Wrote /etc/modprobe.d/x.conf")
            term.show("Wrote /etc/modprobe.d/y.conf")

    def test_plain_unless_asked(self):
        term.set_mode("never")
        self.assertEqual(term.style("x", "bold"), "x")
        term.set_mode("always")
        self.assertEqual(term.style("x", "bold", "red"), "\033[1;31mx\033[0m")

    def test_no_color_environment(self):
        stream = io.StringIO()
        stream.isatty = lambda: True
        with patch.dict(term.os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(term.enabled(stream))
        with patch.dict(term.os.environ, {"NO_COLOR": "", "TERM": "xterm"}):
            self.assertTrue(term.enabled(stream))

    def test_width_ignores_escapes_and_counts_wide_characters(self):
        term.set_mode("always")
        self.assertEqual(term.width(term.bold("abc")), 3)
        self.assertEqual(term.width("内核"), 4)

    def test_table_aligns_styled_and_wide_cells(self):
        term.set_mode("always")
        first, second = term.table([[term.bold("a"), "x"], ["内核", "y"]]).splitlines()
        self.assertEqual(
            term.width(first[: first.index("x")]),
            term.width(second[: second.index("y")]),
        )
