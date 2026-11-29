"""The login notice: which video setups count as running without a driver."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "usr/share/big-driver-manager-cli/video-notice"


def notice(drivers: list[str]) -> str:
    """What the notification shows for DRM cards bound to these drivers, or ""."""
    with TemporaryDirectory() as t:
        drm, bin_dir = Path(t) / "drm", Path(t) / "bin"
        bin_dir.mkdir()
        for index, driver in enumerate(drivers):
            target = Path(t) / "bus" / driver
            target.mkdir(parents=True, exist_ok=True)
            device = drm / f"card{index}" / "device"
            device.mkdir(parents=True)
            (device / "driver").symlink_to(target)
            # A connector: never a card of its own.
            (drm / f"card{index}-HDMI-A-1").mkdir()
        # notify-send stand-in: records what it would show. With the Driver
        # Manager installed its output is the chosen action, so it cannot
        # print there.
        shown = Path(t) / "shown"
        fake = bin_dir / "notify-send"
        fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" >> {shown}\n')
        fake.chmod(0o755)
        env = os.environ | {
            "PATH": f"{bin_dir}:/usr/bin",
            "BIG_DRIVER_MANAGER_DRM": str(drm),
            # This host's own safe video state stays out of the result.
            "BIG_DRIVER_MANAGER_SAFE_VIDEO": str(Path(t) / "safe-video.env"),
            "LANGUAGE": "en",
        }
        subprocess.run([str(SCRIPT)], env=env, check=False, timeout=10)
        return shown.read_text() if shown.exists() else ""


class TestVideoNotice(unittest.TestCase):
    def test_firmware_framebuffer_only_is_no_driver(self):
        for firmware in ("simple-framebuffer", "efi-framebuffer", "vesa-framebuffer"):
            with self.subTest(firmware):
                self.assertIn("No video driver", notice([firmware]))

    def test_a_gpu_driver_says_nothing(self):
        for drivers in (["vmwgfx"], ["amdgpu"], ["i915", "nouveau"], []):
            with self.subTest(drivers):
                self.assertEqual(notice(drivers), "")

    def test_a_gpu_driver_beside_the_boot_framebuffer_says_nothing(self):
        self.assertEqual(notice(["simple-framebuffer", "amdgpu"]), "")

    def test_the_action_opens_the_video_page(self):
        code, opened = self._answer("open")
        self.assertEqual(code, 0)
        self.assertEqual(opened, "--page video\n")

    def test_dismissed_notice_succeeds(self):
        # The user unit fails when the script exits non-zero.
        code, opened = self._answer("")
        self.assertEqual(code, 0)
        self.assertIsNone(opened)

    def _answer(self, choice: str) -> tuple[int, str | None]:
        """Exit code and what the Driver Manager was started with when the
        notification returns *choice*."""
        with TemporaryDirectory() as t:
            drm, bin_dir = Path(t) / "drm", Path(t) / "bin"
            (drm / "card0" / "device").mkdir(parents=True)
            (Path(t) / "efi-framebuffer").mkdir()
            (drm / "card0" / "device" / "driver").symlink_to(
                Path(t) / "efi-framebuffer"
            )
            bin_dir.mkdir()
            opened = Path(t) / "opened"
            for name, body in (
                ("notify-send", f"echo {choice}"),
                ("big-driver-manager", f'printf "%s\\n" "$*" > {opened}'),
            ):
                (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
                (bin_dir / name).chmod(0o755)
            env = os.environ | {
                "PATH": f"{bin_dir}:/usr/bin",
                "BIG_DRIVER_MANAGER_DRM": str(drm),
                # This host's own safe video state stays out of the result.
                "BIG_DRIVER_MANAGER_SAFE_VIDEO": str(Path(t) / "safe-video.env"),
            }
            result = subprocess.run([str(SCRIPT)], env=env, check=False, timeout=10)
            return result.returncode, opened.read_text() if opened.exists() else None
