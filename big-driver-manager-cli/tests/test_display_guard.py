"""The black screen guard: nouveau when the display never comes up."""

import argparse
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import gpu_cli, gpu_fallback
from core.gpu import PciDevice

VGA = 0x030000
ON_NVIDIA = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nvidia")]
ON_NOUVEAU = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")]


def _leave_fallback_state(root: Path) -> None:
    """The files an earlier nouveau fallback and the safe-video memory leave."""
    for relative in (
        gpu_fallback.PERSIST_MODPROBE,
        gpu_fallback.PERSIST_MODULES_LOAD,
        gpu_fallback.PERSIST_REASON,
        *gpu_fallback.SAFE_VIDEO_REMEMBERED,
    ):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("earlier\n")


class TestHelpers(unittest.TestCase):
    def test_graphical_session(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "online",
            "Remote": "no",
        }
        user = {"Type": "x11", "Class": "user", "State": "active", "Remote": "no"}
        tty = {"Type": "tty", "Class": "user", "State": "active", "Remote": "no"}
        ssh = {"Type": "x11", "Class": "user", "State": "active", "Remote": "yes"}
        self.assertTrue(gpu_fallback.graphical_session([tty, greeter]))
        self.assertTrue(gpu_fallback.graphical_session([user]))
        self.assertFalse(gpu_fallback.graphical_session([tty, ssh]))
        self.assertFalse(gpu_fallback.graphical_session([]))

    def test_plasma_login_greeter_counts_only_with_its_compositor(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "active",
            "Remote": "no",
        }
        plasma_login = greeter | {"Name": "plasmalogin"}
        asked = []

        def running(user, process):
            asked.append((user, process))
            return False

        self.assertFalse(gpu_fallback.graphical_session([plasma_login], running))
        self.assertEqual(asked, [("plasmalogin", "kwin_wayland")])
        self.assertTrue(
            gpu_fallback.graphical_session([plasma_login], lambda u, p: True)
        )
        # Other greeters keep counting by their session alone.
        self.assertTrue(
            gpu_fallback.graphical_session([greeter | {"Name": "sddm"}], running)
        )

    def test_nvidia_in_use(self):
        self.assertTrue(gpu_fallback.nvidia_in_use(ON_NVIDIA))
        self.assertFalse(gpu_fallback.nvidia_in_use(ON_NOUVEAU))

    def test_clear_gives_the_driver_its_chance_again(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            _leave_fallback_state(root)
            self.assertEqual(gpu_fallback.persisted_reason(root), "earlier")
            self.assertEqual(len(gpu_fallback.clear_persisted(root)), 5)
            self.assertIsNone(gpu_fallback.persisted_reason(root))
            self.assertEqual(gpu_fallback.clear_persisted(root), [])


class TestDisplayFailed(unittest.TestCase):
    def _run(
        self,
        *,
        scans=ON_NVIDIA,
        uptime=60.0,
        display_manager="plasmalogin.service",
        safe_video=False,
        sessions=(),
    ):
        calls = []
        with TemporaryDirectory() as t:
            (Path(t) / display_manager).touch()
            (Path(t) / "display-manager.service").symlink_to(display_manager)
            safe = Path(t) / "safe-video.env"
            if safe_video:
                safe.write_text("earlier\n")
            with (
                patch.object(
                    gpu_cli, "DISPLAY_MANAGER", Path(t) / "display-manager.service"
                ),
                patch.object(gpu_fallback, "SAFE_VIDEO", safe),
                patch.object(
                    gpu_cli,
                    "_logind_sessions",
                    return_value=None if sessions is None else list(sessions),
                ),
                patch.object(gpu_cli, "_process_running", return_value=True),
                patch.object(gpu_cli, "LOCK", Path(t) / "lock"),
                patch.object(gpu_cli, "_uptime", return_value=uptime),
                patch.object(gpu_cli.gpu, "scan_pci", return_value=scans),
                patch.object(gpu_cli, "_fall_back") as fb,
                patch.object(
                    gpu_cli, "_run", side_effect=lambda c: calls.append(c) or True
                ),
            ):
                code = gpu_cli._display_failed()
            self.safe_video = safe.read_text() if safe.exists() else None
        fb.assert_not_called()  # the driver is never unloaded for a black screen
        return code, calls

    def test_software_first_for_every_gpu(self):
        for scans in (ON_NVIDIA, ON_NOUVEAU):
            with self.subTest(scans[0].driver):
                code, calls = self._run(scans=scans)
                self.assertEqual(code, 0)
                self.assertIn("LIBGL_ALWAYS_SOFTWARE=1\n", self.safe_video)
                self.assertEqual(
                    calls,
                    [
                        [str(gpu_cli.SAFE_VIDEO_VERSIONS), "remember"],
                        ["systemctl", "reset-failed", "display-manager.service"],
                        [
                            "systemctl",
                            "restart",
                            "--no-block",
                            "display-manager.service",
                        ],
                    ],
                )

    def test_software_rendering_once_per_boot(self):
        code, calls = self._run(safe_video=True)
        self.assertEqual((code, calls), (gpu_cli.EXIT_FAILED, []))
        self.assertEqual(self.safe_video, "earlier\n")

    def test_a_session_up_by_the_time_of_the_lock_is_left_alone(self):
        user = {"Type": "wayland", "Class": "user", "State": "active", "Remote": "no"}
        self.assertEqual(self._run(sessions=[user]), (0, []))
        self.assertIsNone(self.safe_video)

    def test_logind_unreachable_never_acts(self):
        self.assertEqual(self._run(sessions=None), (0, []))
        self.assertIsNone(self.safe_video)

    def test_a_late_failure_is_not_the_drivers_start(self):
        self.assertEqual(self._run(uptime=3600), (0, []))

    def test_other_display_managers_blame_nvidia_alone(self):
        for scans, blamed in ((ON_NVIDIA, True), (ON_NOUVEAU, False)):
            with (
                self.subTest(scans[0].driver),
                patch.object(gpu_fallback, "recorded", return_value=None),
                patch.object(gpu_cli, "_nouveau_fallback", return_value=0) as nouveau,
            ):
                code, calls = self._run(scans=scans, display_manager="sddm.service")
                self.assertEqual((code, calls), (0, []))
                self.assertIsNone(self.safe_video)
                self.assertEqual(nouveau.called, blamed)


class TestDisplayCheck(unittest.TestCase):
    def test_any_gpu_waits_for_a_login_screen(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "active",
            "Remote": "no",
            "Name": "plasmalogin",
        }
        with (
            patch.object(gpu_cli.gpu, "scan_pci", return_value=ON_NOUVEAU),
            patch.object(gpu_cli, "_logind_sessions", return_value=[greeter]),
            patch.object(gpu_cli, "_process_running", return_value=True),
            patch.object(gpu_cli, "_display_failed") as failed,
        ):
            self.assertEqual(gpu_cli._display_check(), 0)
        failed.assert_not_called()

    def test_greeter_without_its_compositor_fails_after_the_grace(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "active",
            "Remote": "no",
            "Name": "plasmalogin",
        }
        with (
            patch.object(gpu_cli, "_logind_sessions", return_value=[greeter]),
            patch.object(gpu_cli, "_process_running", return_value=False),
            patch.object(gpu_cli, "GREETER_GRACE", 0.03),
            patch.object(gpu_cli, "DISPLAY_POLL", 0.01),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(gpu_cli, "_display_failed", return_value=0) as failed,
        ):
            gpu_cli._display_check()
        self.assertIn("compositor", failed.call_args.args[0])

    def test_one_failure_without_nouveau_is_the_last(self):
        with (
            patch.object(gpu_cli, "_wait_for_display", side_effect=["first", "second"]),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(gpu_cli, "_display_failed", return_value=0) as failed,
        ):
            gpu_cli._display_check()
        self.assertEqual(failed.call_count, 1)

    def test_session_found(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "online",
            "Remote": "no",
        }
        with (
            patch.object(gpu_cli.gpu, "scan_pci", return_value=ON_NVIDIA),
            patch.object(gpu_cli, "_logind_sessions", return_value=[greeter]),
            patch.object(gpu_cli, "_display_failed") as failed,
        ):
            self.assertEqual(gpu_cli._display_check(), 0)
        failed.assert_not_called()

    def test_nothing_appears_in_time(self):
        with (
            patch.object(gpu_cli.gpu, "scan_pci", return_value=ON_NVIDIA),
            patch.object(gpu_cli, "_logind_sessions", return_value=[]),
            patch.object(gpu_cli, "DISPLAY_TIMEOUT", 0.05),
            patch.object(gpu_cli, "DISPLAY_POLL", 0.01),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(gpu_cli, "_display_failed", return_value=0) as failed,
        ):
            gpu_cli._display_check()
        self.assertIn("no login screen", failed.call_args.args[0])


class TestInstallClearsTheFallback(unittest.TestCase):
    def test_installing_nvidia_again_clears_the_persisted_fallback(self):
        from core import gpu

        plan = gpu.GpuPlan(
            install=["nvidia-utils"], nvidia=gpu.NvidiaChoice(branch="current")
        )
        with TemporaryDirectory() as t:
            root = Path(t)
            for relative in ("etc", "usr", "usr/bin", "usr/lib"):
                (root / relative).mkdir(parents=True, exist_ok=True)
            _leave_fallback_state(root)
            args = argparse.Namespace(root=root, pmconfig=None)
            with (
                patch.object(gpu_cli, "_build_plan", return_value=plan),
                patch.object(gpu_cli.gpu, "installed_packages", return_value=set()),
                patch.object(gpu_cli.gpu, "installed_kernels", return_value=[]),
                patch.object(gpu_cli.subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(gpu_cli._install(args), 0)
            self.assertIsNone(gpu_fallback.persisted_reason(root))


if __name__ == "__main__":
    unittest.main()
