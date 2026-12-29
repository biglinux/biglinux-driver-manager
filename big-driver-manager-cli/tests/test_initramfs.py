"""core.initramfs: a rebuild that failed or was put off is owed until done."""

import runpy
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    display_guard,
    gpu_fallback,
    gpu_mode,
    gpu_setup,
    initramfs,
    mhwd_leftovers,
    pacman,
    pci,
    running_system,
    system_files,
    term,
)
from core.pci import PciDevice
from gpu_fakes import HYBRID, INTEL, VGA
from package_fakes import installed_list

CLEANUP = (
    Path(__file__).resolve().parent.parent
    / "usr/share/libalpm/scripts/big-driver-manager-cleanup"
)


class TestOwedRebuild(unittest.TestCase):
    def test_live_media_never_rebuild_the_initramfs(self):
        """The live system boots the initramfs of its medium."""
        mode_file = gpu_mode.ModeChange(
            mode="integrated", removed=[gpu_mode.MODE_MODPROBE]
        )
        for live in (False, True):
            with (
                TemporaryDirectory() as t,
                patch.object(
                    running_system, "LIVE_MARKER", Path(t) if live else Path(t) / "-"
                ),
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
                patch.object(pci, "scan_pci", return_value=HYBRID),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(gpu_mode, "apply_mode", return_value=mode_file),
                patch.object(gpu_mode, "clear_mode", return_value=mode_file),
                patch.object(
                    gpu_fallback,
                    "clear_persisted",
                    return_value=[gpu_fallback.PERSIST_MODPROBE],
                ),
                patch.object(system_files, "remove_files", return_value=[]),
                patch.object(mhwd_leftovers, "clear_nvidia", return_value=[]),
                patch.object(term, "show"),
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                gpu_setup.apply_mode("integrated", Path("/"), live)
                gpu_setup.clean_up_nvidia(Path("/"), {"mesa"})
                gpu_fallback.let_nvidia_try_again(Path("/"))
            rebuilds = [c for c in run.call_args_list if c.args[0][0] == "mkinitcpio"]
            with self.subTest(live=live):
                self.assertEqual(len(rebuilds), 0 if live else 3)

    def test_failed_mode_rebuild_is_redone(self):
        """The second run finds its files written: only the owed rebuild tells
        it that the initramfs does not hold them."""
        changes = [
            gpu_mode.ModeChange("integrated", written=[gpu_mode.MODE_MODPROBE]),
            gpu_mode.ModeChange("integrated"),
            gpu_mode.ModeChange("integrated"),
        ]
        with (
            TemporaryDirectory() as t,
            patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
            patch.object(pci, "scan_pci", return_value=HYBRID),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(gpu_mode, "apply_mode", side_effect=changes),
            patch.object(term, "show"),
            patch.object(term, "show_error"),
            patch.object(term, "run_shown", return_value=False) as run,
        ):
            codes = [gpu_setup.apply_mode("integrated", Path("/"), False)]
            run.return_value = True
            codes += [
                gpu_setup.apply_mode("integrated", Path("/"), False) for _ in range(2)
            ]
        rebuilds = [c for c in run.call_args_list if c.args[0][0] == "mkinitcpio"]
        self.assertEqual(codes, [term.EXIT_FAILED, 0, 0])
        self.assertEqual(len(rebuilds), 2)

    def test_rebuild_is_owed_while_it_runs(self):
        """Guards: recovery: a power cut stops mkinitcpio with no one left to
        record it."""
        with TemporaryDirectory() as t:
            owed = Path(t) / "state" / "owed"
            seen = []

            def run(_cmd):
                seen.append(owed.exists())
                return True

            with (
                patch.object(initramfs, "REBUILD_OWED", owed),
                patch.object(term, "run_shown", side_effect=run),
            ):
                self.assertTrue(initramfs.rebuild(True))
            self.assertEqual((seen, owed.exists()), ([True], False))

    def test_unwritable_mark_stops_no_recovery(self):
        """Guards: recovery: the state directory cannot be written; the work the
        mark protects runs all the same."""
        nouveau = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        stale = gpu_mode.ModeChange("hybrid", removed=[gpu_mode.MODE_MODPROBE])
        with TemporaryDirectory() as t:
            root = Path(t)
            env = root / "nvidia-vulkan.env"
            (root / "state").symlink_to(root / "missing")
            with (
                patch.object(running_system, "LIVE_MARKER", root / "none"),
                patch.object(initramfs, "REBUILD_OWED", root / "state/owed"),
                patch.object(pci, "scan_pci", return_value=[INTEL, nouveau]),
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(gpu_mode, "apply_mode", return_value=stale),
                patch.object(gpu_fallback, "NVIDIA_VULKAN_ENV", env),
                patch.object(gpu_fallback, "NVIDIA_ICD", root),
                patch.object(gpu_fallback, "PERSIST_MODPROBE", str(root)),
                patch.object(
                    gpu_fallback, "clear_persisted", side_effect=OSError("read-only")
                ),
                patch.object(gpu_fallback, "settle"),
                patch.object(term, "show"),
                patch.object(term, "show_error") as error,
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                with self.subTest("rebuild"):
                    self.assertTrue(initramfs.rebuild(True))
                    run.assert_called_with(["mkinitcpio", "-P"])
                    error.assert_called_once()
                with self.subTest("NVIDIA loaded back"):
                    display_guard._load_nvidia_back()
                    run.assert_called_with(["modprobe", "nvidia_drm"])
                with self.subTest("boot"):
                    self.assertEqual(gpu_setup.boot(), 0)
                    self.assertTrue(env.exists())
                with (
                    self.subTest("login screen on nouveau"),
                    patch.object(
                        gpu_fallback, "persist", side_effect=OSError("disk full")
                    ),
                    patch.object(display_guard, "_restart_display_manager") as restart,
                ):
                    display_guard._restart_without_nvidia("GSP failed", [nouveau])
                    restart.assert_called_once()

    def test_failed_initramfs_rebuild_is_reported(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            owed = root / "var/lib/big-driver-manager/initramfs-rebuild-owed"
            with (
                patch.object(
                    gpu_fallback,
                    "clear_persisted",
                    return_value=[gpu_fallback.PERSIST_MODPROBE],
                ),
                patch.object(running_system, "LIVE_MARKER", root / "none"),
                patch.object(initramfs, "REBUILD_OWED", owed),
                # The running system's own files stay untouched.
                patch.object(system_files, "remove_files", return_value=[]),
                patch.object(mhwd_leftovers, "clear_nvidia", return_value=[]),
                patch.object(
                    gpu_mode,
                    "clear_mode",
                    return_value=gpu_mode.ModeChange("none"),
                ),
                patch.object(term, "run_shown", return_value=False),
                patch.object(term, "show_error") as error,
            ):
                self.assertFalse(gpu_fallback.let_nvidia_try_again(Path("/")))
                self.assertFalse(gpu_setup.clean_up_nvidia(Path("/"), {"mesa"}))
            self.assertEqual(error.call_count, 2)
            self.assertTrue(owed.exists())

    def test_owed_initramfs_rebuild_retried(self):
        # The files are gone after the failure: only the record says so.
        with TemporaryDirectory() as t:
            root = Path(t)
            owed = root / "initramfs-rebuild-owed"
            owed.touch()
            with (
                patch.object(gpu_fallback, "clear_persisted", return_value=[]),
                patch.object(running_system, "LIVE_MARKER", root / "none"),
                patch.object(initramfs, "REBUILD_OWED", owed),
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                self.assertTrue(gpu_fallback.let_nvidia_try_again(Path("/")))
                run.assert_called_once_with(["mkinitcpio", "-P"])
                self.assertFalse(owed.exists())
                self.assertTrue(gpu_fallback.let_nvidia_try_again(Path("/")))
                run.assert_called_once()

    def test_uncleared_file_aborts_the_removal(self):
        """Guards: recovery: a drop-in left behind would name a deleted script."""
        with (
            TemporaryDirectory() as t,
            patch.object(sys, "path", list(sys.path)),
            patch.object(gpu_mode, "clear_mode", side_effect=OSError("read-only")),
            patch.object(gpu_fallback, "clear_persisted", return_value=[]) as fallback,
            patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
            patch.object(Path, "rmdir"),
            self.assertRaises(SystemExit) as exit_,
        ):
            runpy.run_path(str(CLEANUP))
        self.assertEqual(exit_.exception.code, 1)
        fallback.assert_called_once()

    def test_removal_keeps_owed_rebuild_until_done(self):
        cases = (
            # owed before, live, mkinitcpio status, rebuilds, owed after
            (True, False, 1, True, True),
            (True, False, 0, True, False),
            (False, False, FileNotFoundError("mkinitcpio"), False, False),
            (True, False, FileNotFoundError("mkinitcpio"), True, True),
            (True, True, 0, False, False),
            (False, False, 0, False, False),
        )
        for owed_before, live, status, rebuilds, owed_after in cases:
            with TemporaryDirectory() as t:
                owed = Path(t) / "initramfs-rebuild-owed"
                if owed_before:
                    owed.touch()
                marker = Path(t) / "livefs-pkgs.txt"
                if live:
                    marker.touch()
                with (
                    patch.object(sys, "path", list(sys.path)),
                    patch.object(gpu_mode, "clear_mode"),
                    patch.object(gpu_fallback, "clear_persisted", return_value=[]),
                    patch.object(initramfs, "REBUILD_OWED", owed),
                    patch.object(running_system, "LIVE_MARKER", marker),
                    patch.object(Path, "rmdir"),
                    patch.object(subprocess, "run") as run,
                    self.assertRaises(SystemExit) as exit_,
                ):
                    if isinstance(status, OSError):
                        run.side_effect = status
                    else:
                        run.return_value.returncode = status
                    runpy.run_path(str(CLEANUP))
                case = (owed_before, live, status)
                self.assertEqual(exit_.exception.code, 0, case)
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual(commands, [["mkinitcpio", "-P"]] * rebuilds, case)
                self.assertEqual(owed.exists(), owed_after, case)
