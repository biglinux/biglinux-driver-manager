"""The Secure Boot card of the kernel page."""

import unittest
from unittest.mock import MagicMock, patch

from core import secureboot
from core.subprocess_env import CommandError
from gi_fakes import shown_alerts
from package_fakes import package_lists
from page_fakes import ProgressSpy, RebootRoot, pamac
from ui import secureboot_card


class TestSecureBootCard(unittest.TestCase):
    def setUp(self):
        self.card = secureboot_card.SecureBootCard()
        self.card.progress_dialog = self.progress = ProgressSpy()
        self.root = RebootRoot()
        self.card.get_root = lambda: self.root
        lists = patch.object(
            secureboot_card, "shared_lists", return_value=package_lists()
        )
        lists.start()
        self.addCleanup(lists.stop)
        self.leave(secureboot.UNAVAILABLE)

    def leave(self, state: str) -> None:
        """The state the card reads from now on."""

        def refresh(then=None):
            (then or self.card._show_state)(state)

        self.card.refresh = refresh

    def press(self, state: str, *, answer="confirm", succeeded=True) -> MagicMock:
        """Press the card's button in *state*; gives the core's three changes."""
        self.card._show_state(state)
        change = MagicMock()
        for name in ("enable", "repair", "disable"):
            getattr(change, name).return_value = succeeded
        with (
            patch.multiple(
                secureboot,
                enable=change.enable,
                repair=change.repair,
                disable=change.disable,
            ),
            pamac(),
            shown_alerts() as alerts,
        ):
            self.card._button._emit("clicked")
            for alert in alerts:
                alert.answer(answer)
        # Setting up again only completes what the person already confirmed.
        repairs = state in (secureboot.FAILED, secureboot.KEY_MISSING)
        self.assertEqual(len(alerts), 0 if repairs else 1)
        return change

    def test_every_state_says_something_and_offers_one_action(self):
        for state, label in (
            (secureboot.OFF, "Enable"),
            (secureboot.FAILED, "Set up again"),
            (secureboot.KEY_MISSING, "Set up again"),
            (secureboot.CA_LOST, "Disable"),
            (secureboot.PENDING, "Disable"),
            (secureboot.SB_OFF, "Disable"),
            (secureboot.ACTIVE, "Disable"),
            (secureboot.UNREPORTED, "Disable"),
            (secureboot.NO_KERNEL, "Disable"),
            # Enabling would not work there.
            (secureboot.NO_CA, None),
            (secureboot.NO_SPACE, None),
        ):
            with self.subTest(state):
                self.card._show_state(state)
                self.assertTrue(self.card.get_visible())
                self.assertTrue(secureboot_card.state_text(state))
                self.assertEqual(self.card._button.get_visible(), label is not None)
                if label:
                    self.assertEqual(self.card._button.get_label(), label)
        self.card._show_state(secureboot.UNAVAILABLE)
        self.assertFalse(self.card.get_visible())

    def test_the_steps_give_the_password(self):
        for state in (secureboot.PENDING, secureboot.UNREPORTED):
            self.assertIn(secureboot.MOK_PASSWORD, secureboot_card.state_text(state))

    def test_the_state_left_decides_what_is_promised(self):
        # Pamac succeeds even when the package's own setup failed.
        for after, done, restart in (
            (secureboot.PENDING, True, True),
            (secureboot.SB_OFF, True, True),
            (secureboot.ACTIVE, True, False),
            # big-secureboot 1.2.0 records nothing: no restart is promised.
            (secureboot.UNREPORTED, True, False),
            (secureboot.FAILED, False, False),
            (secureboot.KEY_MISSING, False, False),
            (secureboot.OFF, False, False),
        ):
            with self.subTest(after):
                self.setUp()
                self.leave(after)
                self.press(secureboot.OFF).enable.assert_called_once()
                self.assertEqual(self.progress.shown, ["Enabling Secure Boot"])
                self.assertEqual(bool(self.progress.success), done)
                self.assertEqual(bool(self.progress.errors), not done)
                self.assertEqual(self.root.reboot_shown, restart)
                self.assertEqual(self.card._state, after)

    def test_an_enrolled_key_promises_no_blue_screen(self):
        for after in (secureboot.SB_OFF, secureboot.ACTIVE):
            with self.subTest(after):
                self.progress.success.clear()
                self.leave(after)
                self.press(secureboot.FAILED).repair.assert_called_once()
                self.assertEqual(
                    self.progress.success, [secureboot_card.state_text(after)]
                )

    def test_disabling_reports_how_it_ended(self):
        for succeeded in (True, False):
            with self.subTest(succeeded=succeeded):
                self.setUp()
                change = self.press(secureboot.ACTIVE, succeeded=succeeded)
                change.disable.assert_called_once()
                self.assertEqual(self.progress.shown, ["Disabling Secure Boot"])
                self.assertEqual(bool(self.progress.success), succeeded)

    def test_a_no_changes_nothing(self):
        for state in (secureboot.OFF, secureboot.ACTIVE):
            change = self.press(state, answer="cancel")
            self.assertEqual(change.mock_calls, [])

    def test_the_answer_acts_on_the_state_asked_about(self):
        """Guards: concurrency: a refresh turning OFF into FAILED while the
        question is open must not start a privileged repair."""
        self.card._show_state(secureboot.OFF)
        with (
            shown_alerts() as alerts,
            patch.object(self.card, "start_package_operation") as start,
        ):
            self.card._button._emit("clicked")
            self.card._show_state(secureboot.FAILED)
            alerts[0].answer("confirm")
        self.assertIs(start.call_args.args[1], secureboot.enable)

    def test_an_unknown_state_hides_the_card(self):
        self.card._show_state(secureboot.OFF)
        with (
            patch.object(secureboot, "current_state", side_effect=CommandError("x")),
            self.assertLogs(level="WARNING"),
        ):
            self.card._read_state(None)
        self.assertFalse(self.card.get_visible())
