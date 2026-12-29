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
    def test_checkout_runs_its_own_core(self):
        import core_path

        checkout = Path(__file__).resolve().parents[2]
        self.assertTrue((core_path.CORE_DIR / "core").is_dir())
        self.assertTrue(core_path.CORE_DIR.is_relative_to(checkout))


if __name__ == "__main__":
    unittest.main()
