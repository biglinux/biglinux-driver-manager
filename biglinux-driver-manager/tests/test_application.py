"""The program's start, what it remembers of its window and its launcher."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import core_path
from core import secureboot
from core.constants import APP_NAME
from gi.repository import Adw, Gio, GLib
from screen import make_database, make_detection, make_item, settle, texts, until
from ui import application, window

PACKAGE = Path(__file__).resolve().parents[1]


class TestApplication(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.settings = Path(directory.name) / "new" / "settings.json"
        found = make_detection(
            database=make_database(make_item("broadcom-wl", detected=True))
        )
        for stub in (
            patch.object(application, "SETTINGS_FILE", str(self.settings)),
            patch.object(application, "init_app_logging"),
            patch.object(window, "detect", return_value=found),
            patch.object(window, "detect_network_printers", return_value=[]),
            patch.object(window.lts_kernels, "refresh"),
            patch.object(
                secureboot, "current_state", return_value=secureboot.UNAVAILABLE
            ),
        ):
            stub.start()
            self.addCleanup(stub.stop)

    def run_program(
        self, use: Callable[[application.Application], None], *arguments: str
    ) -> None:
        """Start the program with *arguments*, *use* it and close it."""
        app = application.Application()
        app.set_flags(app.get_flags() | Gio.ApplicationFlags.NON_UNIQUE)
        failures = []

        def steps() -> bool:
            try:
                settle()
                use(app)
            except BaseException as failure:  # noqa: BLE001 - raised again below
                failures.append(failure)
            window = app.get_active_window()
            while window is not None:
                window.close()
                settle()
                window = app.get_active_window()
            return GLib.SOURCE_REMOVE

        GLib.idle_add(steps)
        status = app.run(["big-driver-manager", *arguments])
        if failures:
            raise failures[0]
        self.assertEqual(status, 0)

    def test_window_opens_as_it_closed(self):
        self.settings.parent.mkdir()
        for maximized in (False, True):
            # A maximized window keeps the size to go back to.
            saved = {"window_width": 900, "window_height": 650}
            saved["window_maximized"] = maximized
            self.settings.write_text(json.dumps(saved), encoding="utf-8")
            shown = []

            def look(app, shown=shown):
                window = app.get_active_window()
                shown.append((*window.get_default_size(), window.is_maximized()))

            with (
                self.subTest(maximized=maximized),
                patch("os.fsync", side_effect=AssertionError("fsync")),
            ):
                self.run_program(look)
                self.assertEqual(shown, [(900, 650, maximized)])
                self.assertEqual(json.loads(self.settings.read_text()), saved)
        self.assertEqual(os.listdir(self.settings.parent), [self.settings.name])

    def test_the_first_window_leaves_its_size(self):
        self.run_program(lambda app: None)
        self.assertEqual(
            json.loads(self.settings.read_text()).keys(),
            {"window_width", "window_height", "window_maximized"},
        )

    def test_damaged_file_gives_the_defaults(self):
        self.settings.parent.mkdir()
        for damaged in (
            "{invalid json",
            '["window_width"]',
            "",
            '{"window_width": null}',
        ):
            self.settings.write_text(damaged, encoding="utf-8")
            with self.subTest(damaged), self.assertLogs(APP_NAME, "ERROR") as log:
                self.assertEqual(application._read_settings(), application._SETTINGS)
                self.assertIn("not read", log.output[0])

    def test_unwritable_directory_only_skips_saving(self):
        """Guards: recovery: the program opens without its settings directory."""
        self.settings.parent.touch()
        with self.assertLogs(APP_NAME, "ERROR") as log:
            self.run_program(lambda app: None)
        self.assertIn("not saved", log.output[-1])

    def test_a_page_can_be_asked_for(self):
        def look(app):
            page = app.get_active_window()._pages.get_visible_child_name()
            self.assertEqual(page, "video")

        self.run_program(look, "--page", "video")

    def test_a_driver_can_be_asked_for(self):
        def look(app):
            window = app.get_active_window()
            until(window.get_visible_dialog)
            self.assertIn("Install broadcom-wl?", texts(window.get_visible_dialog()))
            window.get_visible_dialog().force_close()

        self.run_program(look, "--install=broadcom-wl")

    def test_a_second_launch_raises_the_window(self):
        def launch_again(app):
            first = app.get_active_window()
            app.activate()
            self.assertEqual(app.get_windows(), [first])

        self.run_program(launch_again)

    def test_quitting_waits_for_the_operation(self):
        """Guards: data: leaving in the middle of a transaction would hide how
        it ends."""

        def quit_during_operation(app):
            window = app.get_active_window()
            window.progress_dialog.show_progress("Installing")
            settle()
            app.activate_action("quit")
            settle()
            self.assertIs(app.get_active_window(), window)
            window.progress_dialog.show_success("Installed")
            window.progress_dialog.force_close()
            settle()
            app.activate_action("quit")
            settle()
            self.assertIsNone(app.get_active_window())

        self.run_program(quit_during_operation)
        self.assertTrue(self.settings.exists())

    def test_about_opens(self):
        def about(app):
            app.activate_action("about")
            settle()
            dialog = app.get_active_window().get_visible_dialog()
            self.assertIsInstance(dialog, Adw.AboutDialog)
            dialog.force_close()

        self.run_program(about)


class TestLauncher(unittest.TestCase):
    def test_a_checkout_runs_its_own_core(self):
        self.assertTrue((core_path.CORE_DIR / "core").is_dir())
        self.assertTrue(core_path.CORE_DIR.is_relative_to(PACKAGE.parent))

    def test_runs_the_interface_beside_it(self):
        with tempfile.TemporaryDirectory() as directory:
            launcher = Path(directory, "usr/bin/big-driver-manager")
            main = Path(directory, "usr/share/big-driver-manager/main.py")
            launcher.parent.mkdir(parents=True)
            main.parent.mkdir(parents=True)
            shutil.copy(PACKAGE / "usr/bin/big-driver-manager", launcher)
            main.write_text("import sys; print(__file__, *sys.argv[1:])")
            link = Path(directory, "launcher")
            link.symlink_to(launcher)
            result = subprocess.run(
                [link, "page"], capture_output=True, text=True, check=True
            )
            self.assertEqual(result.stdout.split(), [str(main), "page"])
