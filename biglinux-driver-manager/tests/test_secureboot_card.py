"""The Secure Boot card of the kernel page."""

from unittest.mock import MagicMock, patch

from core import secureboot
from core.subprocess_env import CommandError
from gi.repository import Gtk
from package_fakes import package_lists
from screen import WindowTest, press, settle, shown, texts, until
from ui import secureboot_card
from ui.secureboot_card import STATE_TEXTS

LABELS = ("Enable", "Set up again", "Disable")


class TestSecureBootCard(WindowTest):
    def setUp(self):
        super().setUp()
        self.state: str | Exception = secureboot.UNAVAILABLE
        self.change = MagicMock()
        for stub in (
            patch.object(secureboot_card, "shared_lists", return_value=package_lists()),
            patch.object(secureboot, "current_state", self.current_state),
            patch.object(secureboot, "enable", self.change.enable),
            patch.object(secureboot, "repair", self.change.repair),
            patch.object(secureboot, "disable", self.change.disable),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.reads = 0

    def current_state(self) -> str:
        self.reads += 1
        if isinstance(self.state, Exception):
            raise self.state
        return self.state

    def open_in(self, state: str | Exception) -> None:
        self.state = state
        reads = self.reads
        self.open("kernel")
        until(lambda: self.reads > reads)
        settle()

    def shown_button(self) -> Gtk.Button | None:
        return next(
            (
                widget
                for widget in shown(self.win._kernel._secureboot_card)
                if isinstance(widget, Gtk.Button) and widget.get_label() in LABELS
            ),
            None,
        )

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
                self.open_in(state)
                self.assert_shown(STATE_TEXTS[state])
                button = self.shown_button()
                self.assertEqual(button and button.get_label(), label)

    def test_hidden_where_it_does_not_apply(self):
        self.open_in(secureboot.UNAVAILABLE)
        self.assertNotIn("Secure Boot", texts(self.page()))
        with self.assertLogs(level="WARNING"):
            self.open_in(CommandError("pacman failed"))
        self.assertNotIn("Secure Boot", texts(self.page()))

    def test_the_steps_give_the_password(self):
        for state in (secureboot.PENDING, secureboot.UNREPORTED):
            self.assertIn(secureboot.MOK_PASSWORD, STATE_TEXTS[state])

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
                self.open_in(secureboot.OFF)
                press(self.shown_button())
                until(self.dialog)
                settle()
                self.state = after
                self.answer("Enable")
                succeeded, said = self.result()
                self.assertEqual(succeeded, done)
                self.assertEqual(self.restart_recommended(), restart)
                if after in (secureboot.SB_OFF, secureboot.ACTIVE):
                    # The key is enrolled: no blue screen is announced.
                    self.assertEqual(said, STATE_TEXTS[after])

    def test_setting_up_again_asks_nothing(self):
        # It only completes what the person already confirmed.
        for state in (secureboot.FAILED, secureboot.KEY_MISSING):
            with self.subTest(state):
                self.change.reset_mock()
                self.open_in(state)
                self.state = secureboot.ACTIVE
                press(self.shown_button())
                self.assertTrue(self.result()[0])
                self.change.repair.assert_called_once()

    def test_disabling_reports_how_it_ended(self):
        for succeeded in (True, False):
            with self.subTest(succeeded=succeeded):
                self.change.disable.return_value = succeeded
                self.open_in(secureboot.ACTIVE)
                press(self.shown_button())
                until(self.dialog)
                settle()
                self.answer("Disable")
                self.assertEqual(self.result()[0], succeeded)

    def test_a_no_changes_nothing(self):
        for state in (secureboot.OFF, secureboot.ACTIVE):
            self.open_in(state)
            press(self.shown_button())
            until(self.dialog)
            settle()
            self.answer("Cancel")
        self.assertEqual(self.change.mock_calls, [])

    def test_the_answer_acts_on_the_state_asked_about(self):
        """Guards: concurrency: a refresh turning OFF into FAILED while the
        question is open must not start a privileged repair."""
        self.open_in(secureboot.OFF)
        press(self.shown_button())
        until(self.dialog)
        self.win._kernel._secureboot_card._show_state(secureboot.FAILED)
        settle()
        self.answer("Enable")
        self.result()
        self.change.enable.assert_called_once()
        self.change.repair.assert_not_called()
