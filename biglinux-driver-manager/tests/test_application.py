"""The program's start, its window's state between launches and its launcher."""

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import core_path
from core.constants import APP_NAME
from ui import application
from utils import style_manager
from utils.ui_constants import WINDOW_MIN_HEIGHT, WINDOW_MIN_WIDTH

PACKAGE = Path(__file__).resolve().parents[1]


class TestSettings(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.file = Path(directory.name) / "settings.json"
        settings_file = patch.object(application, "SETTINGS_FILE", str(self.file))
        settings_file.start()
        self.addCleanup(settings_file.stop)

    def test_the_window_is_restored_from_one_write(self):
        """Guards: persisted format: the smallest window the interface allows is
        restored, and its geometry costs one atomic write, no fsync."""
        geometry = {
            "window_width": WINDOW_MIN_WIDTH,
            "window_height": WINDOW_MIN_HEIGHT,
            "window_maximized": False,
        }
        with (
            patch("os.replace", wraps=os.replace) as replace,  # noqa: TID251 - observes the owner's replace
            patch("os.fsync", side_effect=AssertionError("fsync")),
        ):
            application.SettingsManager().update(**geometry)
        replace.assert_called_once()
        restored = application.SettingsManager()
        self.assertEqual({key: restored.get(key) for key in geometry}, geometry)
        self.assertEqual(restored.get("unknown", "default"), "default")
        self.assertEqual(os.listdir(self.file.parent), [self.file.name])

    def test_a_damaged_file_starts_with_the_defaults(self):
        for damaged in ("{invalid json", '["window_width"]', ""):
            self.file.write_text(damaged, encoding="utf-8")
            with self.subTest(damaged), self.assertLogs(APP_NAME, "ERROR") as log:
                settings = application.SettingsManager()
                self.assertIn("not read", log.output[0])
                self.assertEqual(settings.get("window_width", 1280), 1280)

    def test_a_directory_not_writable_costs_only_the_saving(self):
        """Guards: recovery: the program opens without its settings directory."""
        self.file.touch()
        unreachable = f"{self.file}/new/settings.json"
        with patch.object(application, "SETTINGS_FILE", unreachable):
            with self.assertLogs(APP_NAME, "ERROR"):
                settings = application.SettingsManager()
            with self.assertLogs(APP_NAME, "ERROR") as log:
                settings.update(window_width=900)
        self.assertIn("not saved", log.output[0])
        self.assertEqual(settings.get("window_width"), 900)


class TestApplication(unittest.TestCase):
    def setUp(self):
        self.window = MagicMock()
        self.window.is_maximized.return_value = False
        self.window.get_width.return_value = 1024
        self.window.get_height.return_value = 768
        for stub in (
            patch.object(application, "init_app_logging"),
            patch.object(application, "SettingsManager"),
            patch.object(application, "KernelManagerWindow", return_value=self.window),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.app = application.KernelManagerApplication()

    def test_a_second_launch_raises_the_window(self):
        saved = {"window_width": 900, "window_height": 700, "window_maximized": True}
        self.app.settings_manager.get.side_effect = lambda key, _default: saved[key]
        self.app.on_activate(self.app)
        self.window.set_default_size.assert_called_once_with(900, 700)
        self.window.maximize.assert_called_once()
        self.app._active_window = self.window
        self.app.on_activate(self.app)
        application.KernelManagerWindow.assert_called_once()
        self.assertEqual(self.window.present.call_count, 2)

    def test_closing_saves_the_geometry(self):
        self.assertFalse(self.app._on_window_close(self.window))
        self.app.settings_manager.update.assert_called_once_with(
            window_maximized=False, window_width=1024, window_height=768
        )
        # The size of a maximized window is not the one to go back to.
        self.window.is_maximized.return_value = True
        self.app._on_window_close(self.window)
        self.app.settings_manager.update.assert_called_with(window_maximized=True)

    def test_options_reach_the_window(self):
        self.app._active_window = self.window
        self.app.activate = MagicMock()
        launch = MagicMock()
        options = launch.get_options_dict.return_value.end.return_value
        options.unpack.return_value = {"page": "wifi", "install": "broadcom-wl"}
        self.assertEqual(self.app._on_command_line(self.app, launch), 0)
        self.window.open_page.assert_called_once_with("wifi")
        self.window.request_install.assert_called_once_with("broadcom-wl")

    def test_styles_load_when_gtk_starts(self):
        with patch.object(
            style_manager.Gtk.StyleContext, "add_provider_for_display"
        ) as applied:
            self.app._emit("startup")
        self.assertTrue(Path(applied.call_args.args[1]._loaded_path).is_file())


class TestStart(unittest.TestCase):
    def test_main_returns_the_status_of_the_application(self):
        module = types.ModuleType("ui.application")
        module.KernelManagerApplication = MagicMock()
        module.KernelManagerApplication.return_value.run.return_value = 7
        with (
            patch.dict(sys.modules, {"ui.application": module}),
            patch("signal.signal") as signals,
        ):
            sys.modules.pop("main", None)
            import main

            self.assertEqual(main.main(), 7)
        self.assertEqual(signals.call_count, 2)

    def test_a_checkout_runs_its_own_core(self):
        self.assertTrue((core_path.CORE_DIR / "core").is_dir())
        self.assertTrue(core_path.CORE_DIR.is_relative_to(PACKAGE.parent))

    def test_the_launcher_runs_the_interface_of_its_tree(self):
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
