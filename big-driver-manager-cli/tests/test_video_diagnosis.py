"""core.video_diagnosis: why the screen has no driver."""

import platform
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import gpu_fallback, nvidia_modeset, video_diagnosis
from core.pci import PciDevice
from gpu_fakes import VGA


class TestVideoProblem(unittest.TestCase):
    def test_video_problem_names_the_cause(self):
        nvidia = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nouveau")]
        intel = [PciDevice("0000:00:02.0", "8086", "a7a0", VGA, driver="i915")]
        back = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nvidia")]
        same, mismatch = ("620.70.06", "620.70.06"), ("620.70.06", "580.196.07")
        # devices, (module, userspace), fallback, safe video, firmware gone -> problem
        cases = (
            (nvidia, (None, "620.70.06"), True, False, False, "nvidia-module-missing"),
            (nvidia, mismatch, True, False, False, "nvidia-version-mismatch"),
            (nvidia, same, True, False, True, "nvidia-firmware-missing"),
            (nvidia, same, True, False, False, "nvidia-failed"),
            (back, same, True, False, False, None),
            (nvidia, OSError, True, False, False, None),
            (nvidia, same, False, True, True, "safe-video"),
            (nvidia, (None, None), False, False, False, None),
            (intel, (None, "620.70.06"), False, False, False, None),
        )
        for devices, versions, fallback, safe, firmware, expected in cases:
            # A modinfo that cannot tell names no problem with the module.
            failed = patch.object(
                gpu_fallback.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("modinfo", 10),
            )
            with TemporaryDirectory() as t, failed:
                marker, safe_video = Path(t) / "fallback", Path(t) / "safe-video.env"
                if fallback:
                    marker.write_text("GSP failed\n")
                if safe:
                    safe_video.write_text("LIBGL_ALWAYS_SOFTWARE=1\n")
                problem = video_diagnosis.video_problem(
                    devices,
                    None if versions is OSError else versions,
                    marker,
                    safe_video,
                    Path(t) / "drm",
                    firmware,
                    root=Path(t),
                )
            with self.subTest(versions=versions, fallback=fallback, firmware=firmware):
                self.assertEqual(problem, expected)

    def test_modeset_off_on_screen_card_only(self):
        screen = PciDevice("0000:01:00.0", "10de", "2182", VGA, True, "nvidia")
        hybrid = [
            PciDevice("0000:00:02.0", "8086", "a7a0", VGA, True, "i915"),
            PciDevice("0000:01:00.0", "10de", "2182", VGA, False, "nvidia"),
        ]
        same = ("620.70.06", "620.70.06")
        off = ["nvidia_drm.modeset=0"]
        # devices, modeset (None: only root reads it), Wayland, cmdline -> problem
        for devices, value, wayland, cmdline, expected in (
            ([screen], "N", True, [], "nvidia-modeset-off"),
            ([screen], "Y", True, [], None),
            ([screen], "N", False, [], None),
            (hybrid, "N", True, [], None),
            ([screen], None, True, off, "nvidia-modeset-off"),
            ([screen], None, True, [], None),
        ):
            with (
                TemporaryDirectory() as t,
                patch.object(nvidia_modeset, "MODPROBE_DIRS", ()),
                patch.object(nvidia_modeset, "MODPROBE_PACKAGE_DIRS", ()),
            ):
                modeset = Path(t) / "modeset"
                if value is not None:
                    modeset.write_text(value + "\n")
                problem = video_diagnosis.video_problem(
                    devices,
                    same,
                    Path(t) / "fallback",
                    Path(t) / "safe-video.env",
                    Path(t) / "drm",
                    False,
                    modeset,
                    wayland,
                    Path(t),
                    cmdline,
                )
            with self.subTest(
                hybrid=len(devices) > 1, modeset=value, wayland=wayland, cmdline=cmdline
            ):
                self.assertEqual(problem, expected)

    def test_firmware_framebuffer_only_is_no_driver(self):
        for drivers, expected in (
            (["simple-framebuffer"], True),
            (["simple-framebuffer", "nouveau"], False),
            ([], False),
        ):
            with TemporaryDirectory() as t:
                drm = Path(t) / "drm"
                for index, driver in enumerate(drivers):
                    (Path(t) / driver).mkdir()
                    (drm / f"card{index}" / "device").mkdir(parents=True)
                    (drm / f"card{index}" / "device" / "driver").symlink_to(
                        Path(t) / driver
                    )
                    (drm / f"card{index}-HDMI-A-1").mkdir()
                with self.subTest(drivers=drivers):
                    self.assertEqual(video_diagnosis.firmware_only(drm), expected)

    def test_nvidia_versions_from_module_and_library(self):
        modinfo = subprocess.CompletedProcess([], 0, stdout="620.70.06\n")
        with (
            TemporaryDirectory() as t,
            patch("core.video_diagnosis.subprocess.run", return_value=modinfo),
        ):
            libraries, modules = Path(t) / "lib", Path(t) / "modules"
            libraries.mkdir()
            (libraries / "libnvidia-glcore.so.580.196.07").touch()
            # The update that replaced the running kernel took its modules.
            with self.assertRaises(FileNotFoundError):
                video_diagnosis.nvidia_versions(libraries, modules)
            index = modules / platform.release() / "modules.dep"
            index.parent.mkdir(parents=True)
            index.touch()
            self.assertEqual(
                video_diagnosis.nvidia_versions(libraries, modules),
                ("620.70.06", "580.196.07"),
            )
