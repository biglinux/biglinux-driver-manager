"""The Secure Boot card of the kernel page, on the fake GTK."""

from __future__ import annotations

import importlib
import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(
    0,
    os.path.join(os.path.dirname(__file__), "..", "usr", "share", "big-driver-manager"),
)

from gi_fakes import install_fake_gi, reload_ui_modules, shown_alerts

install_fake_gi()


class ProgressSpy:
    def __init__(self) -> None:
        self.shown, self.success, self.errors = [], [], []

    def show_progress(self, title, message="", cancel_callback=None) -> None:
        self.shown.append(title)

    def update_progress(self, fraction, text) -> None:
        pass

    def append_terminal_output(self, line) -> None:
        pass

    def show_success(self, message) -> None:
        self.success.append(message)

    def show_error(self, message) -> None:
        self.errors.append(message)


class TestSecureBootCard(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()
        self.mod = importlib.import_module("ui.secureboot_card")
        self.sb = importlib.import_module("core.secureboot")
        self.card = self.mod.SecureBootCard()
        self.card.refresh = MagicMock()  # no pacman in tests

    def test_hidden_where_unavailable(self):
        self.card._show_state(self.sb.UNAVAILABLE)
        self.assertFalse(self.card.get_visible())

    def test_every_state_says_something_and_offers_one_action(self):
        for state, label in (
            (self.sb.OFF, "Enable"),
            (self.sb.FAILED, "Set up again"),
            (self.sb.KEY_MISSING, "Set up again"),
            (self.sb.CA_LOST, "Disable"),
            (self.sb.PENDING, "Disable"),
            (self.sb.SB_OFF, "Disable"),
            (self.sb.ACTIVE, "Disable"),
            (self.sb.UNREPORTED, "Disable"),
            (self.sb.NO_KERNEL, "Disable"),
        ):
            with self.subTest(state=state):
                self.card._show_state(state)
                self.assertTrue(self.card.get_visible())
                self.assertTrue(self.mod.state_text(state))
                self.assertEqual(self.card._button.get_label(), label)

    def test_no_button_where_enabling_would_not_work(self):
        for state in (self.sb.NO_CA, self.sb.NO_SPACE):
            with self.subTest(state=state):
                self.card._show_state(state)
                self.assertTrue(self.card.get_visible())
                self.assertTrue(self.mod.state_text(state))
                self.assertFalse(self.card._button.get_visible())
        self.card._show_state(self.sb.OFF)
        self.assertTrue(self.card._button.get_visible())

    def test_the_steps_give_the_password(self):
        self.assertIn(self.sb.MOK_PASSWORD, self.mod.confirm_steps())
        for state in (self.sb.PENDING, self.sb.UNREPORTED):
            self.assertIn(self.sb.MOK_PASSWORD, self.mod.state_text(state))

    def _run(self, state, *, success):
        self.card._show_state(state)
        progress = ProgressSpy()
        self.card.set_progress_dialog(progress)
        manager = MagicMock()
        manager.last_error_hint = None
        self.card.manager = manager
        with shown_alerts() as alerts:
            self.card._button._emit("clicked")
        # Setting up again repairs what the person already asked for.
        repairs = state in (self.sb.FAILED, self.sb.KEY_MISSING)
        self.assertEqual(len(alerts), 0 if repairs else 1)
        for alert in alerts:
            alert.answer("confirm")
        if state == self.sb.OFF:
            action = manager.enable
        elif repairs:
            action = manager.repair
        else:
            action = manager.disable
        action.assert_called_once()
        complete = action.call_args.kwargs["complete_callback"]
        complete(success)
        return progress

    def test_enable_reports_the_state_it_left(self):
        # Pamac succeeds even when the install script's enable failed: the
        # state read afterwards decides between "restart" and a failure.
        for after, ready in (
            (self.sb.PENDING, True),
            (self.sb.FAILED, False),
            (self.sb.KEY_MISSING, False),
        ):
            with self.subTest(after=after):
                self.card.refresh = MagicMock(
                    side_effect=lambda then=None, after=after: then and then(after)
                )
                progress = self._run(self.sb.OFF, success=True)
                self.assertEqual(progress.shown, ["Enabling Secure Boot"])
                self.assertEqual(bool(progress.success), ready)
                self.assertEqual(bool(progress.errors), not ready)
                self.assertEqual(self.card._state, after)

    def test_setup_left_off_is_a_failure(self):
        self.card.refresh = MagicMock(
            side_effect=lambda then=None: then and then(self.sb.OFF)
        )
        progress = self._run(self.sb.OFF, success=True)
        self.assertEqual(progress.success, [])
        self.assertIn("Could not change", str(progress.errors))

    def test_enrolled_key_promises_no_blue_screen(self):
        # Set up again with the key already enrolled: what is left is the
        # firmware switch, or nothing, never the blue screen.
        for after in (self.sb.SB_OFF, self.sb.ACTIVE):
            with self.subTest(after=after):
                self.card.refresh = MagicMock(
                    side_effect=lambda then=None, after=after: then and then(after)
                )
                progress = self._run(self.sb.FAILED, success=True)
                self.assertEqual(progress.success, [self.mod.state_text(after)])

    def test_old_helper_promises_no_restart(self):
        """Guards: regression: big-secureboot 1.2.0 records nothing, so a
        setup it failed was reported as done with a restart to a blue screen."""
        window = MagicMock()
        self.card.get_root = MagicMock(return_value=window)
        self.card.refresh = MagicMock(
            side_effect=lambda then=None: then and then(self.sb.UNREPORTED)
        )
        progress = self._run(self.sb.OFF, success=True)
        self.assertEqual(progress.success, [self.mod.state_text(self.sb.UNREPORTED)])
        window.show_reboot_banner.assert_not_called()

    def test_answer_acts_on_the_state_it_was_asked_in(self):
        """Guards: concurrency: a refresh turning OFF into FAILED while the
        Enable question was open started a privileged repair instead."""
        self.card._show_state(self.sb.OFF)
        self.card.manager = MagicMock()
        with shown_alerts() as alerts:
            self.card._button._emit("clicked")
        self.card._show_state(self.sb.FAILED)
        alerts[0].answer("confirm")
        self.card.manager.enable.assert_called_once()
        self.card.manager.repair.assert_not_called()

    def test_disable_removes_and_reports_a_failure(self):
        progress = self._run(self.sb.ACTIVE, success=False)
        self.assertEqual(progress.shown, ["Disabling Secure Boot"])
        self.assertTrue(progress.errors)

    def test_cancel_does_nothing(self):
        self.card._show_state(self.sb.OFF)
        self.card.manager = MagicMock()
        with shown_alerts() as alerts:
            self.card._button._emit("clicked")
        alerts[0].answer("cancel")
        self.card.manager.enable.assert_not_called()


if __name__ == "__main__":
    unittest.main()
