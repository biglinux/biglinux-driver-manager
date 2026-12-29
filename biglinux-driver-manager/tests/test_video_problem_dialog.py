"""The dialog shown at login when the video is broken: it lists the steps of the
repair, in the order they happen."""

import unittest
from pathlib import Path
from unittest.mock import patch

from core import nvidia_modeset
from core.nvidia_modeset import ModesetSource
from page_fakes import load_script


class TestVideoProblemDialog(unittest.TestCase):
    def setUp(self):
        self.module = load_script("video-problem-dialog")

    def open(self, problem):
        with patch.object(self.module.threading, "Thread"):
            return self.module.VideoProblemWindow(None, problem)

    def steps(self, window) -> list[str]:
        icons = (
            row._children[0]._kwargs["icon_name"] for row in window._steps._children
        )
        return [icon.removesuffix("-symbolic") for icon in icons]

    def test_no_repair_lists_no_steps(self):
        window = self.open("nvidia-failed")
        window._show_driver(None, "", "")
        self.assertEqual(self.steps(window), ["dialog-error"])
        self.assertEqual(window._steps.get_title(), "")
        self.assertTrue(window._primary.get_sensitive())

    def test_mode_setting_steps_come_in_order(self):
        edited = ModesetSource(Path("/etc/modprobe.d/a.conf"), 3, "options")
        boot = ModesetSource(None, 0, "nvidia_drm.modeset=0")
        last = ["dialog-password", "system-reboot"]
        for case, sources, owed, expected in (
            ("line to edit", [edited], False, ["document-edit", *last]),
            ("rebuild owed", [], True, last),
            ("boot option", [boot], False, ["dialog-warning"]),
            ("nothing left", [], False, []),
        ):
            with (
                self.subTest(case),
                patch.object(nvidia_modeset, "editable", lambda s: s is edited),
            ):
                window = self.open("nvidia-modeset-off")
                window._show_sources(sources, owed)
                self.assertEqual(self.steps(window), expected)
                self.assertEqual(window._steps.get_visible(), bool(expected))
