"""What every page shares: an operation and its end, the questions about a
driver, and the wait."""

import unittest
from unittest.mock import patch

from core.operation import Operation
from gi_fakes import shown_alerts
from page_fakes import ProgressSpy
from ui import base_page


class TestOperations(unittest.TestCase):
    def test_reports_to_the_dialog_and_ends(self):
        page = base_page.PackageOperationMixin()
        page.set_progress_dialog(ProgressSpy())
        ended = []

        def work(operation):
            operation.status("asking")
            operation.output("line")
            return operation.fail("refused")

        with patch.object(Operation, "start", Operation.run):
            page.start_package_operation("Installing", work, lambda *r: ended.append(r))
        progress = page.progress_dialog
        self.assertEqual(progress.shown, ["Installing"])
        self.assertEqual(progress.statuses, ["asking"])
        self.assertEqual(progress.output, ["line", "refused"])
        self.assertEqual(ended, [(False, "refused")])


class TestInstallQuestion(unittest.TestCase):
    def test_warns_of_what_the_person_should_weigh(self):
        for package, in_repo, driver, secure_boot, notices in (
            ("brlaser", True, "", True, []),
            ("brlaser", None, "", True, []),
            ("r8152-dkms", True, "r8152", False, ["the built-in driver r8152"]),
            ("r8125-dkms", True, "", True, [base_page.SECURE_BOOT_NOTICE]),
            ("r8125-dkms", True, "", False, []),
            ("mt76-git", False, "", True, [base_page.AUR_NOTICE]),
        ):
            with (
                self.subTest(package, secure_boot=secure_boot),
                patch.object(
                    base_page, "secure_boot_enabled", return_value=secure_boot
                ),
            ):
                body = base_page.install_confirm_body(package, in_repo, driver)
                question, *said = body.split("\n\n")
                self.assertEqual(question, f"Install {package}?")
                self.assertEqual(len(said), len(notices))
                for text, notice in zip(said, notices):
                    self.assertIn(notice, text)


class TestDialogs(unittest.TestCase):
    def test_only_the_confirmation_acts(self):
        for answer, acted in (("cancel", []), ("confirm", ["yes"])):
            done = []
            with self.subTest(answer), shown_alerts() as alerts:
                base_page.present_confirmation(
                    None,
                    "Remove",
                    "Body",
                    "Remove",
                    lambda done=done: done.append("yes"),
                )
                [alert] = alerts
                # Closing the dialog, or Enter, means no.
                self.assertEqual(alert._close_response, "cancel")
                self.assertEqual(alert._default_response, "cancel")
                alert.answer(answer)
                self.assertEqual(done, acted)


class TestWait(unittest.TestCase):
    def test_a_long_one_says_so(self):
        section = base_page.BaseSection()
        with patch.object(base_page.GLib, "timeout_add", return_value=7):
            section._show_loading()
        self.assertEqual(section._loading_label.get_label(), "Loading...")
        section._on_loading_timeout()
        self.assertIn("longer than usual", section._loading_label.get_text())
        section._hide_loading()
        self.assertEqual(section._children, [])
