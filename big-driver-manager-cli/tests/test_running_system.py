"""core.running_system: sessions, chroot and kernel command line."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import running_system


class TestRunningSystem(unittest.TestCase):
    def test_paths_change_only_in_test_mode(self):
        for testing, expected in (("", "/sys"), ("0", "/sys"), ("1", "/tmp/fake")):
            environment = {"BDM_TEST": testing, "BDM_SYS_ROOT": "/tmp/fake"}
            with (
                self.subTest(testing=testing),
                patch.dict(os.environ, environment),
            ):
                self.assertEqual(
                    running_system.overridable("BDM_SYS_ROOT", "/sys"), Path(expected)
                )

    def test_chroot_read_from_systemd_detect_virt(self):
        for code, expected in ((0, True), (1, False)):
            done = subprocess.CompletedProcess([], code)
            with (
                self.subTest(code=code),
                patch.object(
                    running_system.subprocess, "run", return_value=done
                ) as run,
            ):
                self.assertEqual(running_system.in_chroot(), expected)
            self.assertEqual(run.call_args.args[0], ["systemd-detect-virt", "--chroot"])

    def test_latin1_cmdline_is_read(self):
        with TemporaryDirectory() as t:
            cmdline = Path(t) / "cmdline"
            cmdline.write_bytes(b"quiet module_blacklist=nvidia title=\xe9t\xe9\n")
            self.assertIn(
                "module_blacklist=nvidia", running_system.cmdline_args(cmdline)
            )

    def test_only_module_blacklist_forbids_fallback(self):
        self.assertTrue(
            running_system.module_refused(
                "nouveau", ["module_blacklist=nouveau,nova_core"]
            )
        )
        self.assertFalse(
            running_system.module_refused(
                "nouveau", ["modprobe.blacklist=nouveau,nova_core"]
            )
        )
        self.assertFalse(
            running_system.module_refused("nouveau", ["module_blacklist=nvidia"])
        )

    def test_nvidia_kept_off_on_purpose(self):
        blacklisted = ["nomodeset", "module_blacklist=nvidia,nvidia_drm"]
        self.assertTrue(running_system.module_refused("nvidia", blacklisted))
        self.assertFalse(
            running_system.module_refused("nvidia", ["modprobe.blacklist=nvidia"])
        )
        self.assertFalse(
            running_system.module_refused("nvidia", ["module_blacklist=nvidia_uvm"])
        )
