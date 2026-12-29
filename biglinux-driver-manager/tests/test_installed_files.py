"""What the package installs besides Python: the units, the udev rule, and rules
the interface's sources keep that no tool checks."""

import ast
import configparser
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core import driver_database

PACKAGE = Path(__file__).resolve().parents[1]
UNITS = PACKAGE / "usr/lib/systemd/user"


class TestUnits(unittest.TestCase):
    def test_the_check_counts_from_the_end_of_the_last(self):
        """A run lasts as long as its dialogs: counted from its start, one left
        open for a day would be followed at once by the next."""
        timer = configparser.ConfigParser(strict=False)
        timer.optionxform = str
        timer.read(UNITS / "big-driver-manager-check.timer")
        self.assertEqual(
            dict(timer["Timer"]), {"OnStartupSec": "90", "OnUnitInactiveSec": "24h"}
        )

    def test_the_check_runs_for_people_on_a_desktop(self):
        link = UNITS / "timers.target.wants/big-driver-manager-check.timer"
        self.assertEqual(os.readlink(link), "../big-driver-manager-check.timer")
        # Never a login screen's account, only with a display.
        service = (UNITS / "big-driver-manager-check.service").read_text()
        for condition in (
            "ConditionUser=!@system",
            "ConditionEnvironment=!XDG_SESSION_CLASS=greeter",
            "ConditionEnvironment=|WAYLAND_DISPLAY",
            "ConditionEnvironment=|DISPLAY",
        ):
            self.assertIn(condition, service)


class TestDeviceTable(unittest.TestCase):
    """The table udev marks devices by, read by systemd's own tool."""

    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.root = Path(directory.name)
        table = cls.root / "usr/lib/udev/hwdb.d/70-big-driver-manager.hwdb"
        table.parent.mkdir(parents=True)
        cls.lines = subprocess.run(
            [sys.executable, "-B", PACKAGE / "scripts/device-hwdb.py"],
            env={"PYTHONPATH": str(Path(driver_database.__file__).parents[1])},
            stdout=subprocess.PIPE,
            text=True,
            check=True,
        ).stdout
        table.write_text(cls.lines)
        cls.hwdb("update", "--strict", "--usr")

    @classmethod
    def hwdb(cls, *arguments: str) -> str:
        command = ["systemd-hwdb", f"--root={cls.root}", *arguments]
        return subprocess.run(
            command, stdout=subprocess.PIPE, text=True, check=True
        ).stdout

    def test_marks_what_a_driver_is_for_and_nothing_else(self):
        for device, mark in (
            ("usb:v0BDApC811:802.11ac NIC", "BIG_DRIVER_MANAGER=1\n"),
            ("usb:v1D6Bp0002:xHCI Host Controller", ""),
        ):
            with self.subTest(device):
                self.assertEqual(self.hwdb("query", device), mark)

    def test_has_every_usb_device_of_the_database(self):
        database = driver_database.load()
        known = {i for module in database.modules for i in module.ids["usb"]}
        for entry in (*database.printers, *database.scanners):
            known |= entry.usb_ids
        listed = re.findall(r"^usb:v(\w{4})p(\w{4})\*$", self.lines, re.MULTILINE)
        self.assertEqual({f"{v}:{p}".lower() for v, p in listed}, known)

    def test_the_rule_is_valid(self):
        rule = PACKAGE / "usr/lib/udev/rules.d/99-big-driver-manager.rules"
        subprocess.run(["udevadm", "verify", "--no-summary", rule], check=True)


class TestSources(unittest.TestCase):
    def calls(self):
        for path in sorted((PACKAGE / "usr/share/big-driver-manager").rglob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    yield f"{path.name}:{node.lineno}", node

    def test_roles_are_given_at_construction(self):
        # Gtk.Widget.set_accessible_role is a class method in PyGObject: on one
        # label it gives every Gtk.Label of the program that role.
        found = [
            w for w, call in self.calls() if call.func.attr == "set_accessible_role"
        ]
        self.assertEqual(found, [])

    def test_dialog_buttons_are_translated(self):
        found = [
            where
            for where, call in self.calls()
            if call.func.attr == "add_response"
            and isinstance(call.args[1], ast.Constant)
        ]
        self.assertEqual(found, [])
