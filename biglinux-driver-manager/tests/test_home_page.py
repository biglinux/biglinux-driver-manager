"""The home page: this computer's alerts and the video packages worth
installing. Counts read as English does."""

import unittest
from unittest.mock import MagicMock, patch

from page_fakes import ProgressSpy, action_buttons, confirm, make_item, pamac
from ui import home_page, video_problem

MESA = {"name": "mesa", "short": "OpenGL"}
VULKAN = {"name": "vulkan-radeon", "short": "Vulkan"}


class TestHomePage(unittest.TestCase):
    def setUp(self):
        self.navigate, self.refresh = MagicMock(), MagicMock()
        self.page = home_page.HomePage(self.navigate, self.refresh)
        self.progress = ProgressSpy()
        self.page.set_progress_dialog(self.progress)

    def recommended(self) -> str:
        return self.page._rec_desc.get_text()

    def installed_names(self) -> list[str]:
        return [
            row.get_first_child().get_next_sibling().get_first_child().get_label()
            for row in self.page._rec_installed_box._children[1:]
        ]

    def test_recommendations_are_counted_in_every_state(self):
        for missing, installed, said, listed in (
            (
                [],
                [MESA],
                "The recommended video package for your AMD hardware is installed.",
                ["mesa"],
            ),
            (
                [VULKAN],
                [MESA],
                "1 of 2 recommended packages is not installed.",
                ["mesa"],
            ),
            (
                [],
                [MESA, VULKAN],
                "All 2 recommended video packages for your AMD hardware are installed.",
                ["mesa", "vulkan-radeon"],
            ),
        ):
            with self.subTest(said):
                self.page.set_video_recommendations(missing, installed, "AMD")
                self.assertEqual(self.recommended(), said)
                self.assertEqual(self.installed_names(), listed)
                self.assertEqual(len(self.page._rec_rows_box._children), len(missing))
        self.page._on_rec_toggle(self.page._rec_toggle_btn)
        self.assertTrue(self.page._rec_revealer.get_reveal_child())
        self.page.set_video_recommendations([], [], "AMD")
        self.assertFalse(self.page._rec_card.get_visible())

    def test_only_a_device_without_driver_raises_an_alert(self):
        self.page.set_driver_suggestions(
            [
                make_item(
                    "rtl8xxxu",
                    device_driver="rtl8xxxu",
                    detected_device_name="Realtek RTL8192",
                ),
                make_item("rtl8852au", detected_device_name="Realtek RTL8852AU"),
            ]
        )
        [alert] = self.page._alerts
        self.assertIn("Realtek RTL8852AU", alert["message"])
        action_buttons(self.page._alert_box, "Go to drivers")[0]._emit("clicked")
        self.navigate.assert_called_once_with("wifi")
        self.page.clear_alerts()
        self.assertEqual(self.page._alert_box._children, [])

    def test_installs_one_package(self):
        self.page.set_video_recommendations([VULKAN], [], "AMD")
        [button] = action_buttons(self.page._rec_rows_box, "Install")
        with pamac() as asked:
            confirm(button._emit, "clicked")
        self.assertEqual(asked, [{"install": ["vulkan-radeon"]}])
        self.assertEqual(button.get_label(), "Installed")
        self.assertEqual(len(self.progress.success), 1)
        self.refresh.assert_called_once()

    def test_installs_every_recommended_package(self):
        self.page.set_video_recommendations([VULKAN, MESA], [], "AMD")
        with pamac() as asked:
            confirm(self.page._rec_details_btn._emit, "clicked")
        self.assertEqual(asked, [{"install": ["vulkan-radeon", "mesa"]}])
        self.assertFalse(self.page._rec_card.get_visible())
        self.refresh.assert_called_once()

    def test_a_failure_gives_its_reason(self):
        self.page.set_video_recommendations([VULKAN, MESA], [], "AMD")
        [first, _second] = action_buttons(self.page._rec_rows_box, "Install")
        for button in (first, self.page._rec_details_btn):
            with pamac(refused="Pamac was closed"):
                confirm(button._emit, "clicked")
            self.assertIn("Pamac was closed", self.progress.errors[-1])
        self.assertEqual(first.get_label(), "Install")
        self.assertTrue(self.page._rec_card.get_visible())

    def test_a_repaired_problem_waits_for_the_restart(self):
        problem = ("nvidia-failed", "The driver failed", "Why")
        self.page.show_video_problem(problem)
        with patch.object(video_problem, "start_repair") as repair:
            self.page._problem_button._emit("clicked")
        self.assertFalse(self.page._problem_button.get_sensitive())
        done = repair.call_args.args[2]
        done(False, "no repository")
        self.assertIn("no repository", self.progress.errors[-1])
        self.assertTrue(self.page._problem_card.get_visible())
        done(True, "")
        # The driver running until the restart keeps showing the problem.
        self.page.show_video_problem(problem)
        self.assertFalse(self.page._problem_card.get_visible())

    def test_a_problem_without_repair_leads_to_the_video_page(self):
        self.page.show_video_problem(("no-driver", "No driver", "Why"))
        self.page._problem_button._emit("clicked")
        self.navigate.assert_called_once_with("video")
