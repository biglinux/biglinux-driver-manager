"""core.video_diagnosis: why the screen has no driver."""

import os
import platform
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    gpu_fallback,
    nvidia_branches,
    nvidia_modeset,
    safe_video,
    video_diagnosis,
)
from core.pci import PciDevice
from gpu_fakes import CHIPS, FERMI, PASCAL, VGA


class TestVideoProblem(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        # Nothing is wrong with the video until a test writes it.
        for owner, name, value in (
            (gpu_fallback, "MARKER", self.root / "fallback"),
            (gpu_fallback, "persisted_reason", lambda _root: None),
            (safe_video, "SETTINGS", self.root / "safe-video.env"),
            (nvidia_modeset, "PARAMETER", self.root / "modeset"),
            (nvidia_modeset, "MODPROBE_DIRS", ()),
            (nvidia_modeset, "MODPROBE_PACKAGE_DIRS", ()),
            (video_diagnosis, "DRM_CARDS", self.root / "drm"),
        ):
            patcher = patch.object(owner, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_video_problem_names_the_cause(self):
        nvidia = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nouveau")]
        intel = [PciDevice("0000:00:02.0", "8086", "a7a0", VGA, driver="i915")]
        back = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nvidia")]
        same, mismatch = ("620.70.06", "620.70.06"), ("620.70.06", "580.196.07")
        # devices, (module, userspace), fallback, safe video, firmware gone -> problem
        cases = (
            (nvidia, (None, "620.70.06"), True, False, False, "nvidia-module-missing"),
            # The 390 driver's cards: only the newer ones have another branch.
            ([FERMI], (None, "390.157"), True, False, False, None),
            ([PASCAL], (None, "390.157"), True, False, False, "nvidia-module-missing"),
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
            for path, present in (
                (gpu_fallback.MARKER, fallback),
                (safe_video.SETTINGS, safe),
            ):
                path.unlink(missing_ok=True)
                if present:
                    path.write_text("GSP failed\n")
            with (
                self.subTest(versions=versions, fallback=fallback, firmware=firmware),
                # A modinfo that cannot tell names no problem with the module.
                patch.object(
                    video_diagnosis, "nvidia_versions", side_effect=[versions]
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=CHIPS
                ),
                patch.object(
                    video_diagnosis, "nvidia_firmware_missing", return_value=firmware
                ),
            ):
                self.assertEqual(video_diagnosis.video_problem(devices, []), expected)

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
            nvidia_modeset.PARAMETER.unlink(missing_ok=True)
            if value is not None:
                nvidia_modeset.PARAMETER.write_text(value + "\n")
            display = "wayland-0" if wayland else ""
            with (
                self.subTest(
                    hybrid=len(devices) > 1,
                    modeset=value,
                    wayland=wayland,
                    cmdline=cmdline,
                ),
                patch.dict(os.environ, {"WAYLAND_DISPLAY": display}),
                patch.object(video_diagnosis, "nvidia_versions", return_value=same),
            ):
                self.assertEqual(
                    video_diagnosis.video_problem(devices, cmdline), expected
                )

    def test_firmware_framebuffer_only_is_no_driver(self):
        for drivers, expected in (
            (["simple-framebuffer"], True),
            (["simple-framebuffer", "nouveau"], False),
            ([], False),
        ):
            with (
                TemporaryDirectory() as t,
                patch.object(video_diagnosis, "DRM_CARDS", Path(t, "drm")) as drm,
            ):
                for index, driver in enumerate(drivers):
                    (Path(t) / driver).mkdir()
                    (drm / f"card{index}" / "device").mkdir(parents=True)
                    (drm / f"card{index}" / "device" / "driver").symlink_to(
                        Path(t) / driver
                    )
                    (drm / f"card{index}-HDMI-A-1").mkdir()
                with self.subTest(drivers=drivers):
                    self.assertEqual(video_diagnosis.firmware_only(), expected)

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
