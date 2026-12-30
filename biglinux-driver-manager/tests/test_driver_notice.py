"""The notice of missing drivers: when one is shown, what it lists and where
its buttons lead."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import devices, driver_database, pacman
from core.devices import Device
from core.driver_database import FirmwareEntry, PeripheralEntry
from core.driver_matching import Suggestion
from gi.repository import Adw, Gio
from screen import buttons, load_script, make_database, make_item, press, settle, texts
from ui import driver_notice, launch
from ui.state_file import add_ignored, read_names

ADAPTER = Suggestion(
    "0BDA:C811",
    "Realtek RTL8811CU",
    make_item("rtl8821cu", package="rtl8821cu-dkms-git"),
)
FIRMWARE = Suggestion(
    "fw:b43-firmware", "", make_item("b43-firmware", FirmwareEntry, category="wifi")
)


class TestWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ignored = f"{directory.name}/ignored.json"

    def open(self, *found: Suggestion) -> driver_notice.DriverNotice:
        window = driver_notice.DriverNotice(self.app, list(found), self.ignored)
        self.addCleanup(window.destroy)
        window.present()
        settle()
        return window

    def test_lists_every_driver_in_one_window(self):
        window = self.open(ADAPTER, FIRMWARE)
        said = "\n".join(texts(window))
        for text in (
            "Drivers available",
            "Realtek RTL8811CU",
            "Package: rtl8821cu-dkms-git",
            "Package: b43-firmware",
        ):
            self.assertIn(text, said)
        self.assertEqual(window.get_focus().get_label(), "Open Driver Manager")

    def test_leads_to_driver_or_list(self):
        for found, arguments in (
            ((ADAPTER,), ["--install", "rtl8821cu-dkms-git"]),
            ((ADAPTER, FIRMWARE), []),
        ):
            with (
                self.subTest(found),
                patch.object(launch.subprocess, "run") as started,
            ):
                window = self.open(*found)
                press(buttons(window, "Open Driver Manager")[0])
                command = started.call_args[0][0]
                program = command.index("big-driver-manager")
                self.assertEqual(command[0], "systemd-run")
                self.assertEqual(command[program + 1 :], arguments)
                self.assertFalse(window.get_visible())

    def test_failed_start_reaches_the_journal(self):
        with (
            patch.object(launch.subprocess, "run", side_effect=OSError("no bus")),
            patch("sys.stderr") as journal,
        ):
            press(buttons(self.open(ADAPTER), "Open Driver Manager")[0])
        self.assertIn("no bus", str(journal.write.call_args_list))

    def test_checkbox_silences_the_devices(self):
        press(buttons(self.open(ADAPTER, FIRMWARE), "Close")[0])
        self.assertEqual(read_names(self.ignored), [])
        window = self.open(ADAPTER, FIRMWARE)
        window._ignore.set_active(True)
        press(buttons(window, "Close")[0])
        self.assertEqual(read_names(self.ignored), ["0BDA:C811", "fw:b43-firmware"])


class TestScript(unittest.TestCase):
    """A computer with a Wi-Fi adapter and an all-in-one, no driver installed
    and one firmware file missing."""

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.module = load_script("driver-notice")
        self.ignored = f"{directory.name}/ignored.json"
        self.shown_file = Path(directory.name, "state/shown")
        self.installed: dict[str, str] = {}
        usb = {"ids": {"usb": frozenset({"0bda:c811"})}}
        all_in_one = {"usb_ids": frozenset({"04f9:0216"})}
        firmware = {"files": frozenset({"/usr/lib/firmware/b43.fw"})}
        database = make_database(
            make_item("rtl8821cu", **usb),
            make_item("b43-firmware", FirmwareEntry, **firmware),
            make_item("brprint", PeripheralEntry, **all_in_one),
            make_item("brscan", PeripheralEntry, category="scanner", **all_in_one),
        )
        connected = [Device("usb", "0bda:c811"), Device("usb", "04f9:0216")]
        for stub in (
            patch.object(self.module, "IGNORED_FILE", self.ignored),
            patch.object(self.module, "SHOWN_FILE", self.shown_file),
            patch.object(driver_database, "load", return_value=database),
            patch.object(devices, "scan_devices", return_value=connected),
            patch.object(
                devices, "missing_firmware", return_value={"/usr/lib/firmware/b43.fw"}
            ),
            patch.object(pacman, "installed_versions", lambda: self.installed),
            patch("core.driver_matching.device_name", return_value="A device"),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def offered(self, *arguments: str) -> list[str]:
        """The packages the window shown offers, none when none is shown."""
        with (
            patch.object(self.module.sys, "argv", ["driver-notice.py", *arguments]),
            patch.object(launch, "run_window") as run_window,
            patch.object(driver_notice, "DriverNotice") as window,
        ):
            self.module.main()
            if not run_window.called:
                return []
            [[build], _named] = run_window.call_args
            build(None)
        [_app, found, _ignored_file] = window.call_args[0]
        return [suggestion.entry.package for suggestion in found]

    def test_whole_computer_or_plugged_device(self):
        # udev names a device in lowercase.
        self.assertEqual(self.offered("04f9:0216"), ["brprint", "brscan"])
        self.shown_file.unlink()
        self.assertEqual(
            self.offered(), ["rtl8821cu", "brprint", "brscan", "b43-firmware"]
        )

    def test_silent_about_driven_or_ignored(self):
        self.installed = {"brprint": "1-1"}
        add_ignored(self.ignored, "0bda:C811", "fw:b43-firmware")
        self.assertEqual(self.offered("0bda:c811"), [])
        self.assertFalse(self.shown_file.exists())
        self.assertEqual(self.offered(), ["brscan"])

    def test_login_check_repeats_nothing_for_an_hour(self):
        self.assertEqual(self.offered("04f9:0216"), ["brprint", "brscan"])
        # The printer's notice silences only the printer.
        self.assertEqual(self.offered(), ["rtl8821cu", "b43-firmware"])
        self.assertEqual(self.offered(), [])
        self.assertTrue(self.offered("0bda:c811"))
        long_ago = self.shown_file.stat().st_mtime - 3601
        os.utime(self.shown_file, (long_ago, long_ago))
        self.assertEqual(len(self.offered()), 4)

    def test_notice_shown_where_nothing_is_saved(self):
        self.shown_file.parent.mkdir(mode=0o500)
        with patch("sys.stderr") as journal:
            self.assertTrue(self.offered())
        self.assertIn("not saved", str(journal.write.call_args_list))

    def test_nothing_to_tell_loads_no_toolkit(self):
        """It runs at each login and for each listed device plugged in."""
        script = """
import runpy, sys
from pathlib import Path
program = Path(sys.argv.pop())
sys.path.insert(0, str(program.parent))
import core_path
from core import devices, pacman
devices.scan_devices, devices.missing_firmware = list, set
pacman.installed_versions = dict
runpy.run_path(str(program), run_name="__main__")
sys.exit("gi" in sys.modules)
"""
        result = subprocess.run(
            ["python", "-B", "-c", script, self.module.__file__], check=False
        )
        self.assertEqual(result.returncode, 0)
