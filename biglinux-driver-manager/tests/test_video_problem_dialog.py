"""The window shown at login when the video is broken: what the repair does,
and what it leaves to the person."""

import unittest
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import nvidia_modeset, video_diagnosis
from core.gpu_drivers import VideoDriver
from core.nvidia_modeset import ModesetSource
from gi.repository import Adw, Gio, Gtk
from screen import buttons, load_script, press, settle, texts, until
from ui import video_problem
from ui.state_file import read_ignored

MODESET_OFF = "nvidia-modeset-off"
DRIVER = VideoDriver(name="nvidia-580xx", version="580.1", branch="580xx")
MANAGER = "Open Driver Manager"
REPAIR = "Repair driver"
TITLE, EXPLANATION = video_diagnosis.problem_text("nvidia-failed")


class ProblemWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)
        cls.module = load_script("video-problem-dialog")

    def setUp(self):
        self.driver: VideoDriver | None | Exception = DRIVER
        self.sources: list[ModesetSource] = []
        self.repaired = (True, "")
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.rebuild_owed = Path(directory.name, "rebuild")
        self.ignored = f"{directory.name}/ignored.json"
        for stub in (
            patch.object(video_problem, "recommended_driver", self._driver),
            patch.object(video_problem, "card_name", return_value="GeForce GTX 1050"),
            patch.object(video_problem, "modeset_sources", lambda: self.sources),
            patch.object(video_problem, "start_repair", self._repair),
            patch.object(self.module.initramfs, "REBUILD_OWED", self.rebuild_owed),
            patch.object(self.module, "IGNORED_FILE", self.ignored),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def _driver(self) -> VideoDriver | None:
        if isinstance(self.driver, Exception):
            raise self.driver
        return self.driver

    def _repair(self, page, problem, on_done, driver=None):
        self.asked = (problem, driver)
        page.start_operation(
            "Repairing",
            lambda operation: self.repaired[0] or operation.fail(self.repaired[1]),
            on_done,
        )

    def open(self, problem: str) -> Gtk.Window:
        """The window once it knows what it can do."""
        self.win = self.module.VideoProblemWindow(self.app, problem)
        self.addCleanup(self.win.destroy)
        self.win.present()
        until(self.win._primary.is_sensitive)
        settle()
        return self.win

    def main_button(self) -> str:
        """What the default button says; it has the focus."""
        button = self.win.get_default_widget()
        self.assertIs(self.win.get_focus(), button)
        return button.get_label()

    def assert_shown(self, *expected: str) -> None:
        said = texts(self.win)
        for text in expected:
            self.assertIn(text, said)

    def repair(self) -> None:
        press(buttons(self.win, REPAIR)[0])
        progress = self.win.progress_dialog
        until(progress.get_can_close)
        settle()


class TestRepairs(ProblemWindowTest):
    def test_the_driver_it_installs(self):
        self.open("nvidia-failed")
        self.assertEqual(self.main_button(), REPAIR)
        self.assert_shown(
            TITLE,
            EXPLANATION,
            "Installs the NVIDIA 580xx driver 580.1",
            "Recommended for GeForce GTX 1050",
            "Asks for the administrator password",
            "Ends with a restart",
        )
        self.repair()
        self.assertEqual(self.asked, ("nvidia-failed", DRIVER))

    def test_missing_driver_leads_to_manager(self):
        for answer, said in (
            (None, "No NVIDIA driver supports this graphics card."),
            (OSError("no database"), "no database"),
        ):
            with self.subTest(answer):
                self.driver = answer
                self.open("nvidia-failed")
                self.assert_shown(said)
                self.assertEqual(self.main_button(), MANAGER)
                self.assertEqual(buttons(self.win, REPAIR), [])
                self.assertEqual(len(buttons(self.win, MANAGER)), 1)
                self.assertNotIn(EXPLANATION, texts(self.win))

    def test_the_settings_it_edits(self):
        path = Path("/etc/modprobe.d/a.conf")
        # The comment as read from a Latin-1 file, which GTK refuses.
        setting = "options nvidia_drm modeset=0 # antiga configura\udce7ao"
        edited = ModesetSource(path, 3, setting)
        packaged = ModesetSource(Path("/usr/lib/modprobe.d/b.conf"), 7, "options")
        boot = ModesetSource(None, 0, "nvidia_drm.modeset=0")
        edit = f"Comments out line 3 of {path}"
        left = "/usr/lib/modprobe.d/b.conf turns it off on line 7"
        remove = "Remove nvidia_drm.modeset=0 from the boot options"
        password = "Asks for the administrator password"
        for name, sources, owed, steps, button in (
            ("all", [boot, packaged, edited], False, [edit, remove, left], REPAIR),
            ("only a rebuild", [], True, [password], REPAIR),
            ("none", [packaged, boot], False, [left, remove], MANAGER),
        ):
            with (
                self.subTest(name),
                patch.object(nvidia_modeset, "editable", lambda s: s is edited),
            ):
                self.sources = sources
                self.rebuild_owed.unlink(missing_ok=True)
                if owed:
                    self.rebuild_owed.touch()
                self.open(MODESET_OFF)
                self.assert_shown(*steps)
                self.assertEqual(password in texts(self.win), button == REPAIR)
                self.assertEqual(self.main_button(), button)

    def test_repair_ends_offering_restart(self):
        self.open("nvidia-failed")
        self.repair()
        self.assertIn(
            video_problem.success_text("nvidia-failed"), texts(self.win.progress_dialog)
        )
        press(buttons(self.win.progress_dialog, "Close")[0])
        self.assert_shown("NVIDIA driver repaired", "Later")
        self.assertEqual(buttons(self.win, MANAGER), [])
        failed = CompletedProcess([], 1, stderr="Operation inhibited by a backup")
        with patch.object(self.module.subprocess, "run", return_value=failed) as run:
            press(buttons(self.win, "Restart now")[0])
            until(self.win.get_visible_dialog)
        self.assertEqual(run.call_args[0][0], ["systemctl", "reboot"])
        self.assertIn(
            "Operation inhibited by a backup", texts(self.win.get_visible_dialog())
        )
        self.assertTrue(buttons(self.win, "Restart now")[0].is_sensitive())

    def test_failed_repair_can_be_repeated(self):
        self.repaired = (False, "The mirrors did not answer")
        self.open("nvidia-failed")
        self.repair()
        self.assertIn(
            "Repairing the driver failed.\n\nThe mirrors did not answer",
            texts(self.win.progress_dialog),
        )
        press(buttons(self.win.progress_dialog, "Close")[0])
        self.assertTrue(buttons(self.win, REPAIR)[0].is_sensitive())


class TestWindow(ProblemWindowTest):
    def test_unrepairable_problem_leads_to_manager(self):
        for problem in video_diagnosis.PROBLEM_TEXT.keys() - video_problem.REPAIRABLE:
            with (
                self.subTest(problem),
                patch.object(self.module, "open_driver_manager") as opened,
            ):
                window = self.open(problem)
                self.assertEqual(self.main_button(), MANAGER)
                press(buttons(window, MANAGER)[0])
                opened.assert_called_once_with(window)
                self.assertFalse(window.get_visible())

    def test_shown_until_dismissed_for_good(self):
        self.open(MODESET_OFF)
        press(buttons(self.win, "Not now")[0])
        self.assertEqual(self.started(MODESET_OFF), 1)
        self.open(MODESET_OFF)
        self.win._ignore.set_active(True)
        press(buttons(self.win, "Not now")[0])
        self.assertEqual(read_ignored(self.ignored), [MODESET_OFF])
        self.assertEqual(self.started(MODESET_OFF), 0)
        self.assertEqual(self.started("nvidia-failed"), 1)

    def started(self, *arguments: str) -> int:
        """How many windows the program opens for *arguments*."""
        with (
            patch.object(self.module.sys, "argv", ["dialog", *arguments]),
            patch.object(self.module, "run_window") as run_window,
        ):
            self.module.main()
        return run_window.call_count

    def test_only_a_known_problem_is_accepted(self):
        for arguments in ((), ("something",), ("nvidia-failed", "more")):
            with self.subTest(arguments), self.assertRaises(SystemExit) as refused:
                self.started(*arguments)
            self.assertIn("Usage", str(refused.exception.code))
