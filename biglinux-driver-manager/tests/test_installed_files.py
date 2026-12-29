"""What the package installs besides Python: the units, the udev rule, and rules
the interface's sources keep that no tool checks."""

import ast
import configparser
import os
import unittest
from pathlib import Path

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

    def test_plugging_in_a_hub_tells_nobody(self):
        rule = PACKAGE / "usr/lib/udev/rules.d/99-big-driver-manager.rules"
        self.assertIn('bDeviceClass}!="09"', rule.read_text())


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
