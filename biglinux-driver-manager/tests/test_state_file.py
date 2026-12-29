"""The files the program keeps for the person: settings and ignored devices."""

import io
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from utils.state_file import add_ignored, read_ignored, replace_file


class TestStateFile(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "new" / "ignored.json"

    def test_an_ignored_name_is_kept_once(self):
        self.assertEqual(read_ignored(str(self.path)), [])
        for name in ("0BDA:8153", "fw:b43-firmware", "0BDA:8153"):
            add_ignored(str(self.path), name)
        self.assertEqual(read_ignored(str(self.path)), ["0BDA:8153", "fw:b43-firmware"])

    def test_a_damaged_list_is_reported(self):
        """Guards: persisted data: never read as an empty list that the next
        ignore writes over silently."""
        self.path.parent.mkdir()
        for damaged in ('["0BDA:81', '{"0BDA:8153": true}', '["0BDA:8153", 1]'):
            for ask, kept in (
                (lambda: read_ignored(str(self.path)), []),
                (lambda: add_ignored(str(self.path), "1234:5678"), ["1234:5678"]),
            ):
                self.path.write_text(damaged, encoding="utf-8")
                with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    ask()
                    self.assertIn("not read", stderr.getvalue())
                    self.assertEqual(read_ignored(str(self.path)), kept)

    def test_a_failed_write_keeps_the_previous_file(self):
        """Guards: persisted data: whole, and with no temporary file behind."""
        replace_file(str(self.path), "before")
        with self.assertRaises(UnicodeEncodeError):
            replace_file(str(self.path), "\ud800")
        self.assertEqual(self.path.read_text(encoding="utf-8"), "before")
        self.assertEqual(os.listdir(self.path.parent), [self.path.name])
