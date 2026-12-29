import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import logging_config


class TestLogging(unittest.TestCase):
    def test_without_a_log_file_the_console_still_logs(self):
        with TemporaryDirectory() as directory:
            taken = Path(directory) / "logs"
            taken.touch()
            with patch.object(logging_config, "LOG_DIR", str(taken / "app")):
                logger = logging_config.init_app_logging()
        self.addCleanup(logger.handlers.clear)
        self.assertEqual(len(logger.handlers), 1)
