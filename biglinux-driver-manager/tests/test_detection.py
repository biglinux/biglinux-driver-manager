"""What detection gathers, and which pages lose their answer when a step fails."""

import unittest
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

from core import devices, driver_database, driver_matching, pacman
from core.devices import Device
from core.driver_database import DriverDatabase, DriverModule, FirmwareEntry
from core.subprocess_env import CommandError
from package_fakes import package_lists
from screen import AMD, make_item, make_kernel
from ui import detection, video_problem


def detect(packages=None, **steps):
    """Detection on a computer with one Wi-Fi adapter. *steps* give what a
    step of ui.detection answers, or the error it raises."""
    module = make_item("rtl8821cu", DriverModule, ids={"usb": frozenset({"0bda:c811"})})
    firmware = make_item("bt-firmware", FirmwareEntry, category="bluetooth")
    found = {
        "load": DriverDatabase(modules=[module], firmware=[firmware]),
        "scan_devices": [Device("usb", "0bda:c811")],
        "missing_firmware": set(),
        "graphics_cards": [AMD],
        "get_video_drivers": [],
        "detect": None,
        "_kernels": ([make_kernel("linux612")], "linux612", []),
        "last_sync_age_days": 2.0,
        "wired_links": [],
    } | steps
    owners = {
        "load": driver_database,
        "scan_devices": devices,
        "missing_firmware": devices,
        "wired_links": devices,
        "detect": video_problem,
        "last_sync_age_days": pacman,
    }
    packages = packages or package_lists(installed=["mesa"], offered=["rtl8821cu"])
    with ExitStack() as stack:
        stack.enter_context(patch.object(pacman, "shared_lists", return_value=packages))
        stack.enter_context(
            patch.object(driver_matching, "device_name", return_value="Wi-Fi")
        )
        for name, answer in found.items():
            failed = isinstance(answer, Exception)
            stack.enter_context(
                patch.object(
                    owners.get(name, detection),
                    name,
                    side_effect=answer if failed else None,
                    return_value=None if failed else answer,
                )
            )
        return detection.detect()


class TestDetection(unittest.TestCase):
    def test_marks_the_driver_of_a_device(self):
        found = detect()
        [module] = found.database.modules
        self.assertTrue(module.detected)
        self.assertTrue(module.in_repo)
        self.assertEqual([s.entry for s in found.suggestions], [module])
        self.assertEqual(found.failed_pages, set())
        self.assertEqual(found.running_kernel, "linux612")
        self.assertEqual(found.mesa_variant["id"], "stable")

    def test_failed_step_costs_its_pages(self):
        for step, pages in (
            ("_kernels", {"kernel", "installed"}),
            ("graphics_cards", {"video"}),
            ("get_video_drivers", {"video", "installed"}),
            ("missing_firmware", {"bluetooth"}),
            ("wired_links", {"ethernet"}),
            ("last_sync_age_days", set()),
            ("detect", set()),
        ):
            with self.subTest(step), self.assertLogs(level="ERROR"):
                found = detect(**{step: RuntimeError("boom")})
                self.assertEqual(found.failed_pages, pages)
                self.assertTrue(found.database.modules[0].detected)

    def test_unread_repositories_leave_offers_unknown(self):
        partly = package_lists(offered=["rtl8821cu"], errors=["error: extra.db"])
        unread = package_lists()
        unread.repositories = MagicMock(side_effect=CommandError("no database"))
        for packages in (partly, unread):
            found = detect(packages)
            self.assertIsNone(found.offered)
            self.assertIsNone(found.database.modules[0].in_repo)
            self.assertEqual(found.failed_pages, set())

    def test_no_answer_without_devices_or_packages(self):
        unread = package_lists()
        unread.installed = MagicMock(side_effect=CommandError("unread"))
        with self.assertRaises(CommandError):
            detect(unread)
        with self.assertRaises(OSError):
            detect(scan_devices=OSError("no sysfs"))
