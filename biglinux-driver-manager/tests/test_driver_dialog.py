"""The dialog that offers the driver of a device just found."""

import io
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from page_fakes import load_script
from utils.state_file import add_ignored


class TestDriverDialog(unittest.TestCase):
    def setUp(self):
        self.module = load_script("udev-driver-dialog")
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.keep_in(f"{self.directory}/ignored.json")

    def keep_in(self, path: str) -> None:
        self.ignored = path
        stub = patch.object(self.module, "_IGNORED_FILE", path)
        stub.start()
        self.addCleanup(stub.stop)

    def test_an_ignored_device_is_known_in_any_case(self):
        key = self.module._blacklist_key("device-ids", "0bda", "8153", "r8152-dkms")
        self.assertFalse(self.module._is_blacklisted(key))
        add_ignored(self.ignored, "0BDA:8153")
        self.assertTrue(self.module._is_blacklisted(key))
        other = self.module._blacklist_key("device-ids", "0BDA", "8179", "x")
        self.assertFalse(self.module._is_blacklisted(other))

    def test_firmware_is_ignored_by_its_package(self):
        self.assertEqual(
            self.module._blacklist_key("firmware", "0000", "0000", "b43-firmware"),
            "fw:b43-firmware",
        )

    def test_a_list_that_cannot_be_saved_still_closes_it(self):
        with open(f"{self.directory}/file", "w", encoding="utf-8"):
            pass
        self.keep_in(f"{self.directory}/file/ignored.json")
        dialog = self.module.DriverDialog("usb", "1", "2", "device-ids", "n", "p", "d")
        dialog._ignore_switch = MagicMock()
        with (
            patch.object(dialog, "quit") as closed,
            patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            dialog._on_close(None)
        self.assertIn("not saved", stderr.getvalue())
        closed.assert_called_once()
