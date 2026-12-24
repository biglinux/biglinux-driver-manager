"""main.py, the interface entry point, and core_path.py, which finds its core."""

import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(
    0,
    os.path.join(os.path.dirname(__file__), "..", "usr", "share", "big-driver-manager"),
)


class TestMainEntrypoint(unittest.TestCase):
    def test_main_initializes_signals_and_runs_application(self):
        fake_ui_module = types.ModuleType("ui.application")
        fake_app = MagicMock()
        fake_app.run.return_value = 7
        fake_ui_module.KernelManagerApplication = MagicMock(return_value=fake_app)

        with (
            patch.dict(sys.modules, {"ui.application": fake_ui_module}),
            patch("signal.signal") as signal_mock,
        ):
            if "main" in sys.modules:
                sys.modules.pop("main", None)
            import main

            result = main.main()

        self.assertEqual(result, 7)
        self.assertEqual(signal_mock.call_count, 2)
        fake_app.run.assert_called_once()


class TestCorePath(unittest.TestCase):
    def test_root_ignores_the_core_override(self):
        """Guards: security refusal: a kept environment (sudo -E) must not
        make root import a user's code."""
        import core_path

        with patch.dict(os.environ, {"BDM_CLI_DIR": "/home/user/core"}):
            for uid, read in ((1000, True), (0, False)):
                with (
                    self.subTest(uid=uid),
                    patch.object(core_path.os, "geteuid", return_value=uid),
                ):
                    found = Path("/home/user/core") in core_path._candidates()
                    self.assertEqual(found, read)


if __name__ == "__main__":
    unittest.main()
