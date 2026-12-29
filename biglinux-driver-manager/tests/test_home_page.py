"""The home page: this computer's alerts and the video packages worth
installing."""

from unittest.mock import patch

from core import gpu_drivers, nvidia_modeset, video_diagnosis
from core.driver_database import FirmwareEntry, PeripheralEntry
from core.driver_matching import Suggestion
from core.gpu_drivers import VideoDriver
from core.graphics_cards import GraphicsCard
from screen import (
    NVIDIA,
    WindowTest,
    buttons,
    make_detection,
    make_item,
    make_kernel,
    press,
    texts,
)
from ui import video_problem

FAILED = ("nvidia-failed", "NVIDIA driver did not start", "Why it did not")


class TestAlerts(WindowTest):
    def test_a_computer_in_order_has_none(self):
        self.open()
        for label in ("Go to drivers", "Manage", "Try Again", "Repair driver"):
            self.assertEqual(buttons(self.page(), label), [], label)
        self.assert_not_shown("last updated")

    def test_what_lacks_a_driver(self):
        for entry, device, said in (
            (
                make_item("rtl8852au", package="rtl8852au-dkms"),
                "Realtek RTL8852AU",
                "A compatible driver is available: rtl8852au-dkms",
            ),
            (
                make_item("b43-firmware", FirmwareEntry, category="dvb"),
                "",
                "A device lacks its firmware, which is available: b43-firmware",
            ),
            (
                make_item("brlaser", PeripheralEntry),
                "Brother HL-1110",
                "Brother HL-1110 may need its driver, which is available: brlaser",
            ),
        ):
            with self.subTest(entry.name):
                self.open(suggestions=[Suggestion("key", device, entry)])
                self.assert_shown(said)
                press(self.button("Go to drivers"))
                self.assertEqual(
                    self.win._pages.get_visible_child_name(), entry.category
                )

    def test_an_obsolete_kernel_leads_to_its_page(self):
        self.open(
            kernels=[make_kernel("linux612"), make_kernel("linux61", obsolete=True)]
        )
        self.assert_shown("Kernel linux61 is obsolete")
        press(self.button("Manage"))
        self.assertEqual(self.win._pages.get_visible_child_name(), "kernel")

    def test_an_old_package_database_is_dated(self):
        for age, said in ((13.9, None), (14.0, "14 days ago"), (30.4, "30 days ago")):
            with self.subTest(age):
                self.open(sync_age_days=age)
                if said:
                    self.assert_shown(said)
                else:
                    self.assert_not_shown("last updated")


class TestVideoProblem(WindowTest):
    def test_one_repaired_waits_for_the_restart(self):
        driver = VideoDriver("video-nvidia", branch="current", recommended=True)
        # The driver running until the restart keeps the problem.
        self.open(video_problem=FAILED)
        with (
            patch.object(gpu_drivers, "get_video_drivers", return_value=[driver]),
            patch.object(gpu_drivers, "repair_driver", return_value=True) as repair,
            patch.object(
                video_diagnosis, "nvidia_versions", return_value=("620.1", "620.1")
            ),
            patch.object(
                video_diagnosis, "nvidia_firmware_missing", return_value=False
            ),
        ):
            press(self.button("Repair driver"))
            succeeded, said = self.result()
        self.assertEqual(repair.call_args.args[1], driver)
        self.assertTrue(succeeded)
        self.assertIn("Restart the computer", said)
        self.assertTrue(self.restart_recommended())
        self.assert_not_shown("NVIDIA driver did not start")

    def test_a_failed_repair_can_be_tried_again(self):
        self.open(video_problem=FAILED)
        with patch.object(gpu_drivers, "get_video_drivers", return_value=[]):
            press(self.button("Repair driver"))
            succeeded, said = self.result()
        self.assertFalse(succeeded)
        self.assertIn("No NVIDIA driver supports this graphics card.", said)
        self.assertFalse(self.restart_recommended())
        self.assertTrue(self.button("Repair driver").is_sensitive())

    def test_one_without_repair_leads_to_the_video_page(self):
        self.open(video_problem=("no-driver", "No graphics driver", "Why"))
        press(self.button("Manage"))
        self.assertEqual(self.win._pages.get_visible_child_name(), "video")


class TestInstalledAgain(WindowTest):
    """A repair succeeds once the disk holds what the next boot needs."""

    def repaired(self, versions, *, firmware_missing=False) -> bool:
        driver = VideoDriver("video-nvidia", branch="current", recommended=True)
        self.open(video_problem=FAILED)
        with (
            patch.object(gpu_drivers, "get_video_drivers", return_value=[driver]),
            patch.object(gpu_drivers, "repair_driver", return_value=True),
            patch.object(video_diagnosis, "nvidia_versions", side_effect=versions),
            patch.object(
                video_diagnosis,
                "nvidia_firmware_missing",
                return_value=firmware_missing,
            ),
        ):
            press(self.button("Repair driver"))
            return self.result()[0]

    def test_the_module_and_its_libraries_must_agree(self):
        for versions, firmware_missing, repaired in (
            ([("620.1", "620.1")], False, True),
            ([("620.1", "620.1")], True, False),
            ([("620.1", "580.1")], False, False),
            ([(None, "620.1")], False, False),
            # The running kernel was replaced: its modules tell nothing.
            (FileNotFoundError, False, True),
        ):
            with self.subTest(versions=versions, firmware_missing=firmware_missing):
                self.assertEqual(
                    self.repaired(versions, firmware_missing=firmware_missing), repaired
                )

    def test_mode_setting_is_on_once_nothing_turns_it_off(self):
        left = nvidia_modeset.ModesetSource(None, 0, "nvidia_drm.modeset=0")
        for sources, repaired in (([], True), ([left], False)):
            self.open(video_problem=(video_problem.MODESET_OFF, "Off", "Why"))
            with (
                self.subTest(sources=sources),
                patch.object(video_problem.root_command, "run", return_value=True),
                patch.object(video_problem, "modeset_sources", return_value=sources),
            ):
                press(self.button("Repair driver"))
                self.assertEqual(self.result()[0], repaired)


class TestRecommendedPackages(WindowTest):
    # An AMD card with Mesa Stable: vulkan-radeon and lib32-vulkan-radeon are
    # worth having; the repositories say which can be.
    VULKAN = "vulkan-radeon"
    VULKAN_32 = "lib32-vulkan-radeon"

    def open_with(self, installed: list[str], offered: list[str]) -> None:
        self.open(installed=dict.fromkeys(["mesa", *installed], "1"), offered=offered)

    def test_they_are_counted_in_every_state(self):
        for installed, offered, said in (
            (
                [self.VULKAN],
                [],
                "The recommended video package for your AMD hardware is installed.",
            ),
            (
                [self.VULKAN, self.VULKAN_32],
                [],
                "All 2 recommended video packages for your AMD hardware are installed.",
            ),
            (
                [self.VULKAN],
                [self.VULKAN_32],
                "1 of 2 recommended packages is not installed.",
            ),
            (
                [],
                [self.VULKAN, self.VULKAN_32],
                "2 of 2 recommended packages are not installed.",
            ),
        ):
            with self.subTest(said):
                self.open_with(installed, offered)
                self.assert_shown(said)
                self.assertEqual(len(buttons(self.page(), "Install")), len(offered))
        self.open(cards=[GraphicsCard("other", "Matrox G200", "mgag200")])
        self.assert_not_shown("Recommended for your hardware")

    def test_installs_one(self):
        self.open_with([], [self.VULKAN, self.VULKAN_32])
        self.ask("Install", self.VULKAN_32)
        self.found = make_detection(
            installed=dict.fromkeys(["mesa", self.VULKAN_32], "1"),
            offered=[self.VULKAN, self.VULKAN_32],
        )
        self.answer("Install")
        self.assertTrue(self.result()[0])
        self.assertEqual(self.asked, [{"install": [self.VULKAN_32]}])
        self.assertFalse(self.restart_recommended())
        self.assert_shown("1 of 2 recommended packages is not installed.")

    def test_installs_all(self):
        self.open_with([], [self.VULKAN, self.VULKAN_32])
        question = self.ask("Install all 2 recommended")
        for name in (self.VULKAN, self.VULKAN_32):
            self.assertIn(name, "\n".join(texts(question)))
        self.answer("Install All")
        self.assertTrue(self.result()[0])
        self.assertEqual(self.asked, [{"install": [self.VULKAN, self.VULKAN_32]}])

    def test_a_failure_gives_its_reason(self):
        self.refused = "Pamac was closed"
        self.open_with([], [self.VULKAN, self.VULKAN_32])
        for label, about, answer in (
            ("Install", f"Install {self.VULKAN}", "Install"),
            ("Install all 2 recommended", "", "Install All"),
        ):
            self.ask(label, about)
            self.answer(answer)
            succeeded, said = self.result()
            with self.subTest(label):
                self.assertFalse(succeeded)
                self.assertIn("Pamac was closed", said)

    def test_the_proprietary_driver_changes_what_is_worth(self):
        self.open(cards=[NVIDIA], installed={"mesa": "1", "nvidia-utils": "1"})
        self.assert_shown("libva-nvidia-driver", "opencl-nvidia")
        self.assert_not_shown("vulkan-nouveau")
