"""core.running_system: sessions, chroot and kernel command line."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import running_system


class TestRunningSystem(unittest.TestCase):
    def test_no_x11_session(self):
        plasma = "usr/share/wayland-sessions/plasma.desktop"
        plasma_x11 = "usr/share/xsessions/plasmax11.desktop"
        gnome = "usr/share/wayland-sessions/gnome.desktop"
        gnome_x11 = "usr/share/xsessions/gnome-xorg.desktop"
        xfce = "usr/share/xsessions/xfce.desktop"
        for sessions, expected in (
            ((plasma,), True),
            ((gnome,), True),
            ((plasma, gnome), True),
            ((plasma, plasma_x11), False),
            ((gnome, gnome_x11), False),
            ((plasma, gnome, xfce), False),
            ((xfce,), False),
            # SDDM and GDM read /usr/local/share too.
            ((plasma, "usr/local/share/xsessions/i3.desktop"), False),
            (("usr/local/share/wayland-sessions/sway.desktop",), True),
            # A dangling link ("@") is no session.
            ((plasma, "usr/share/xsessions/gone.desktop@"), True),
            (("usr/share/wayland-sessions/gone.desktop@",), False),
            # An empty session directory, then none at all.
            (("usr/share/wayland-sessions/",), False),
            ((), False),
        ):
            with self.subTest(sessions=sessions), TemporaryDirectory() as t:
                for relative in sessions:
                    path = Path(t) / relative.removesuffix("@")
                    if relative.endswith("/"):
                        path.mkdir(parents=True)
                        continue
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if relative.endswith("@"):
                        path.symlink_to(Path(t) / "nonexistent.desktop")
                    else:
                        path.write_text("[Desktop Entry]\n")
                self.assertEqual(running_system.no_x11_session(Path(t)), expected)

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

    def test_module_blacklist_forbids_the_fallback_modprobe_blacklist_does_not(self):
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
