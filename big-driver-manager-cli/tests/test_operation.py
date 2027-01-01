"""A change to the system: Pamac's window, a command as root, and how whoever
asked for it hears how it went."""

import os
import threading
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core import driver_installer, pamac_window, root_command
from core.operation import Operation
from core.subprocess_env import CommandError
from package_fakes import package_lists


class Followed:
    """An operation that keeps what it told."""

    def __init__(self):
        self.statuses, self.lines, self.ended = [], [], []
        self.operation = Operation(
            self.statuses.append,
            self.lines.append,
            lambda *result: self.ended.append(result),
        )


class TestOperation(unittest.TestCase):
    def test_background_work_reports_its_end(self):
        ended = threading.Event()
        results = []

        def done(succeeded, failure):
            results.append((succeeded, failure, threading.current_thread()))
            ended.set()

        Operation(Mock(), Mock(), done).start(lambda _operation: True)
        self.assertTrue(ended.wait(5))
        self.assertEqual(results[0][:2], (True, ""))
        self.assertIsNot(results[0][2], threading.current_thread())

    def test_no_thread_ends_it_as_failed(self):
        followed, work = Followed(), Mock()
        no_thread = RuntimeError("can't start new thread")
        with patch.object(threading.Thread, "start", side_effect=no_thread):
            followed.operation.start(work)
        self.assertEqual(followed.ended, [(False, "can't start new thread")])
        work.assert_not_called()

    def test_an_error_ends_it_as_failed(self):
        for error, reason in (
            (OSError("disk error"), "OSError: disk error"),
            (CommandError("unread"), "unread"),
        ):
            followed = Followed()
            with self.subTest(error=error), self.assertLogs(level="ERROR"):
                followed.operation.run(Mock(side_effect=error))
                self.assertEqual(followed.ended, [(False, reason)])
                self.assertEqual(followed.lines, [reason])


class TestPamacWindow(unittest.TestCase):
    def _apply(self, returncode=0, found="/usr/bin/pamac-installer", **packages):
        followed = Followed()
        with (
            patch.object(pamac_window.shutil, "which", return_value=found),
            patch.object(pamac_window, "_PACMAN_LOCAL_DB", os.path.dirname(__file__)),
            patch.object(pamac_window.subprocess, "run") as run,
        ):
            run.return_value.returncode = returncode
            applied = pamac_window.apply(followed.operation, **packages)
        return applied, run, followed

    def test_the_whole_transaction_at_once(self):
        applied, run, followed = self._apply(
            install=["linux612", "linux612-headers"], remove=["linux66"], build=["x"]
        )
        self.assertTrue(applied)
        self.assertEqual(
            run.call_args.args[0],
            [
                "/usr/bin/pamac-installer",
                "linux612",
                "linux612-headers",
                "--remove",
                "linux66",
                "--build",
                "x",
            ],
        )
        self.assertTrue(followed.statuses)

    def test_failure_says_whether_packages_changed(self):
        for touched, wanted in ((False, "did not apply"), (True, "a later step")):
            with (
                self.subTest(touched=touched),
                TemporaryDirectory() as local,
                patch.object(pamac_window, "_PACMAN_LOCAL_DB", local),
                patch.object(pamac_window.shutil, "which", return_value="/p"),
            ):
                os.utime(local, ns=(1, 1))

                def pamac(*_args, local=local, touched=touched, **_kwargs):
                    if touched:
                        os.mkdir(os.path.join(local, "r8101-dkms-1.035.03-2"))
                    return SimpleNamespace(returncode=1)

                followed = Followed()
                with patch.object(pamac_window.subprocess, "run", pamac):
                    applied = pamac_window.apply(
                        followed.operation, build=["r8101-dkms"]
                    )
                self.assertFalse(applied)
                self.assertIn(wanted, followed.operation.failure)

    def test_option_like_name_never_reaches_pamac(self):
        applied, run, _followed = self._apply(install=["--no-confirm"])
        self.assertFalse(applied)
        run.assert_not_called()

    def test_without_pamac_nothing_runs(self):
        applied, run, followed = self._apply(found=None, install=["x"])
        self.assertFalse(applied)
        run.assert_not_called()
        self.assertIn("pamac-installer", followed.operation.failure)


class TestRootCommand(unittest.TestCase):
    def test_every_line_arrives(self):
        followed = Followed()
        script = ["sh", "-c", "echo start; echo; printf 'end\\nlast'"]
        self.assertTrue(root_command.run(followed.operation, script))
        self.assertEqual(followed.lines[1:], ["start", "end", "last"])

    def test_failure_gives_the_exit_code(self):
        followed = Followed()
        script = ["sh", "-c", "echo 'error: no space'; exit 3"]
        self.assertFalse(root_command.run(followed.operation, script))
        self.assertIn("error: no space", followed.lines)
        self.assertIn("3", followed.operation.failure)


class TestDriverInstall(unittest.TestCase):
    """Repository packages directly, AUR ones built, a DKMS module in the same
    transaction as the headers its build needs."""

    def _install(self, package, packages):
        operation = Followed().operation
        with (
            patch.object(driver_installer.pacman, "shared_lists", lambda: packages),
            patch.object(pamac_window, "apply", return_value=True) as apply,
        ):
            self.assertTrue(driver_installer.install_package(operation, package))
        apply.assert_called_once()
        request = apply.call_args.kwargs
        return request["install"], request.get("build", [])

    def test_repository_package_is_installed(self):
        packages = package_lists(
            installed=["linux618"], offered=["linux618-headers", "hplip", "wl-dkms"]
        )
        for package, needed in (("hplip", []), ("wl-dkms", ["linux618-headers"])):
            with self.subTest(package):
                self.assertEqual(
                    self._install(package, packages), ([*needed, package], [])
                )

    def test_aur_dkms_builds_with_prerequisites(self):
        packages = package_lists(
            installed=["linux72-comm", "base-devel"],
            offered=["dkms", "base-devel", "linux72-comm-headers"],
        )
        self.assertEqual(
            self._install("rtw89-dkms-git", packages),
            (["linux72-comm-headers", "dkms"], ["rtw89-dkms-git"]),
        )

    def test_aur_non_dkms_is_only_built(self):
        self.assertEqual(
            self._install("some-printer-driver", package_lists(offered=["mesa"])),
            ([], ["some-printer-driver"]),
        )

    def test_unread_repositories_build_nothing(self):
        """Pamac resolves the name, never an AUR build."""
        partial = package_lists(offered=["mesa"], errors=["error: extra.db"])
        unread = SimpleNamespace(repositories=Mock(side_effect=CommandError("unread")))
        for packages in (partial, unread):
            self.assertEqual(
                self._install("broadcom-wl", packages), (["broadcom-wl"], [])
            )
