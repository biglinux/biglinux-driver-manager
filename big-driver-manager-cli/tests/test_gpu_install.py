"""core.gpu_install: installing and removing the drivers."""

import argparse
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    gpu_cli,
    gpu_fallback,
    gpu_install,
    gpu_plan,
    gpu_report,
    gpu_setup,
    kernel_packages,
    nvidia_branches,
    nvidia_modeset,
    pacman,
    pamac,
    pci,
    privileged,
    running_system,
    system_files,
    target_root,
    term,
)
from core.pci import PciDevice
from core.subprocess_env import CommandError
from gpu_fakes import ADA, VGA
from package_fakes import installed_list, repository_list


class TestOptions(unittest.TestCase):
    def test_free_from_cmdline(self):
        args = argparse.Namespace(free=False, from_cmdline=True)
        with patch.object(running_system, "cmdline_args", return_value=["driver=free"]):
            self.assertFalse(gpu_install._nonfree(args))
        with patch.object(running_system, "cmdline_args", return_value=["quiet"]):
            self.assertTrue(gpu_install._nonfree(args))

    def test_installer_skips_nvidia_failed_live(self):
        nouveau = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nouveau")]
        working = [
            *nouveau,
            PciDevice("0000:02:00.0", "10de", "2182", VGA, driver="nvidia"),
        ]
        # root, fallback recorded in this live boot, cards -> nonfree
        cases = (
            (None, "GSP failed", nouveau, True),
            (Path("/mnt"), None, nouveau, True),
            (Path("/mnt"), "GSP failed", nouveau, False),
            (Path("/mnt"), "GSP failed", working, True),
        )
        for root, reason, devices, expected in cases:
            args = argparse.Namespace(free=False, from_cmdline=True, root=root)
            with (
                patch.object(running_system, "cmdline_args", return_value=["quiet"]),
                patch.object(gpu_fallback, "recorded", return_value=reason),
                patch.object(pci, "scan_pci", return_value=devices),
                self.subTest(root=root, reason=reason, cards=len(devices)),
            ):
                self.assertEqual(gpu_install._nonfree(args), expected)

    def test_plan_reads_the_target_sessions(self):
        kepler = PciDevice("0000:01:00.0", "10de", "1004", VGA)
        chips = {
            "1004": nvidia_branches.NvidiaChip("1004", "GTX 780", "470.xx", frozenset())
        }
        for x11, expected in ((False, None), (True, "470xx")):
            with TemporaryDirectory() as t:
                root = Path(t)
                sessions = ["wayland-sessions/plasma.desktop"]
                if x11:
                    sessions.append("xsessions/plasmax11.desktop")
                for relative in sessions:
                    path = root / "usr/share" / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("[Desktop Entry]\n")
                args = argparse.Namespace(
                    root=root,
                    pmconfig=None,
                    free=False,
                    nvidia_branch=None,
                    no_load=False,
                )
                with (
                    patch.object(pci, "scan_pci", return_value=[kepler]),
                    patch.object(
                        pacman, "repositories", return_value=repository_list()
                    ),
                    patch.object(
                        running_system, "detect_virtualization", return_value=None
                    ),
                    patch.object(
                        nvidia_branches, "load_supported_gpus", return_value=chips
                    ),
                ):
                    plan = gpu_install.plan_from_options(args, set(), ["linux-big"])
            with self.subTest(x11=x11):
                self.assertEqual(plan.nvidia.branch, expected)


class TestInstallWithPacman(unittest.TestCase):
    def test_install_runs_pacman_then_files_then_units(self):
        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"],
            services=["switcheroo-control.service"],
            files={gpu_plan.NVIDIA_MODULES_LOAD: gpu_plan.NVIDIA_MODULES_LOAD_TEXT},
        )
        with TemporaryDirectory() as t:
            args = argparse.Namespace(
                root=Path(t), pmconfig=Path("/opt/mhwd/pacman-mhwd.conf"), no_load=False
            )
            with (
                patch.object(gpu_install, "plan_from_options", return_value=plan),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(gpu_install.install_with_pacman(args), 0)
            commands = [c.args[0] for c in run.call_args_list]
            # The offline repository is synced first, then installed from
            self.assertEqual(
                commands[0],
                [
                    "pacman",
                    "-Sy",
                    "--noconfirm",
                    "--config",
                    "/opt/mhwd/pacman-mhwd.conf",
                    "--root",
                    t,
                ],
            )
            # Downloaded before anything is removed or installed
            self.assertEqual(commands[1][:2], ["pacman", "-Sw"])
            self.assertEqual(commands[2][:2], ["pacman", "-S"])
            self.assertIn("--root", commands[2])
            self.assertEqual(commands[3][:3], ["systemctl", "--root", t])
            self.assertTrue((Path(t) / gpu_plan.NVIDIA_MODULES_LOAD).is_file())

    def test_install_loads_the_driver_only_on_the_running_system(self):
        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"], load=[["modprobe", "nvidia_drm"]]
        )
        for root, expected in ((None, True), (Path("/mnt"), False)):
            args = argparse.Namespace(root=root, pmconfig=None, no_load=False)
            with (
                patch.object(gpu_install, "plan_from_options", return_value=plan),
                patch.object(target_root, "refusal", return_value=None),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(system_files, "write_files", return_value=[]),
                patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(gpu_install.install_with_pacman(args), 0)
            commands = [c.args[0] for c in run.call_args_list]
            with self.subTest(root=root):
                self.assertEqual(["modprobe", "nvidia_drm"] in commands, expected)

    def test_a_driver_that_does_not_load_now_is_not_a_failure(self):
        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"], load=[["modprobe", "nvidia_drm"]]
        )
        args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
        with (
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(system_files, "write_files", return_value=[]),
            patch.object(running_system, "in_chroot", return_value=True),
            patch.object(subprocess, "run") as run,
        ):
            run.side_effect = [type("R", (), {"returncode": c})() for c in (0, 0, 1)]
            self.assertEqual(gpu_install.install_with_pacman(args), 0)

    def test_failed_pacman_stops_before_files(self):
        plan = gpu_plan.GpuPlan(
            install=["x"], files={gpu_plan.NVIDIA_MODULES_LOAD: "x"}
        )
        with TemporaryDirectory() as t:
            args = argparse.Namespace(root=Path(t), pmconfig=None, no_load=False)
            with (
                patch.object(gpu_install, "plan_from_options", return_value=plan),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = 1
                self.assertEqual(
                    gpu_install.install_with_pacman(args), term.EXIT_FAILED
                )
            self.assertFalse((Path(t) / gpu_plan.NVIDIA_MODULES_LOAD).exists())

    def _install(self, plan, results, running=True):
        args = argparse.Namespace(
            root=None if running else Path("/mnt"), pmconfig=None, no_load=False
        )
        with (
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(target_root, "refusal", return_value=None),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(system_files, "write_files", return_value=[]),
            patch.object(gpu_fallback, "let_nvidia_try_again"),
            patch.object(gpu_setup, "_integrated_mode", return_value=False),
            patch.object(gpu_fallback, "verify_nvidia") as verify,
            patch.object(gpu_install, "_fall_back_if_driverless") as fall_back,
            patch.object(gpu_setup, "_module_exists", return_value=True),
            patch.object(running_system, "in_chroot", return_value=True),
            patch.object(subprocess, "run") as run,
        ):
            run.side_effect = [type("R", (), {"returncode": c})() for c in results]
            code = gpu_install.install_with_pacman(args)
        return code, [c.args[0] for c in run.call_args_list], verify, fall_back

    def test_missing_driver_packages_change_nothing(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            kernels=["linux-big"],
            unavailable=["linux-big-nvidia-open"],
        )
        code, commands, _, fall_back = self._install(plan, [])
        self.assertEqual((code, commands), (term.EXIT_FAILED, []))
        fall_back.assert_called_once()

    def test_a_failing_service_does_not_skip_the_driver_check(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            install=["nvidia-utils"],
            load=[["modprobe", "nvidia_drm"]],
            services=["switcheroo-control.service", "spice-vdagentd.socket"],
        )
        # download, install, modprobe, enable (fails), enable (ok)
        code, commands, verify, _ = self._install(plan, [0, 0, 0, 1, 0])
        self.assertEqual(code, 0)
        verify.assert_called_once()
        self.assertEqual(commands[-1][-1], "spice-vdagentd.socket")

    def test_integrated_mode_neither_loads_nor_checks_nvidia(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            install=["nvidia-utils"],
            load=[["modprobe", "nvidia_drm"]],
        )
        with patch.object(gpu_setup, "_integrated_mode", return_value=True):
            args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
            with (
                patch.object(gpu_install, "plan_from_options", return_value=plan),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(system_files, "write_files", return_value=[]),
                patch.object(gpu_fallback, "let_nvidia_try_again"),
                patch.object(gpu_fallback, "verify_nvidia") as verify,
                patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                gpu_install.install_with_pacman(args)
        verify.assert_not_called()
        self.assertNotIn(
            ["modprobe", "nvidia_drm"], [c.args[0] for c in run.call_args_list]
        )

    def test_failed_live_install_falls_back(self):
        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"],
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
        )
        args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
        with (
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(gpu_install, "_fall_back_if_driverless") as fall_back,
            patch.object(subprocess, "run") as run,
        ):
            run.return_value.returncode = 1
            self.assertEqual(gpu_install.install_with_pacman(args), term.EXIT_FAILED)
        fall_back.assert_called_once()

    def test_failed_install_keeps_nvidia_beside_an_unsupported_card(self):
        chips = {
            "28a0": nvidia_branches.NvidiaChip("28a0", "RTX 4060", None, frozenset()),
            "1004": nvidia_branches.NvidiaChip(
                "1004", "GTX 780", "470.xx", frozenset()
            ),
        }
        kepler = PciDevice("0000:02:00.0", "10de", "1004", VGA)
        working = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nvidia")
        for devices, falls_back in (
            ([working, kepler], False),
            ([working, ADA], True),
            ([ADA, kepler], True),
            ([working], False),
        ):
            with (
                self.subTest(devices=devices),
                patch.object(nvidia_modeset, "PARAMETER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=chips
                ),
                patch.object(gpu_fallback, "fall_back") as fall_back,
            ):
                gpu_install._fall_back_if_driverless("the install failed")
                self.assertEqual(fall_back.called, falls_back)

    def test_unread_packages_still_leave_a_card_with_a_driver(self):
        undriven = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
        working = PciDevice("0000:02:00.0", "10de", "28a0", VGA, driver="nvidia")
        args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
        for devices, falls_back in (([undriven], True), ([undriven, working], False)):
            with (
                self.subTest(devices=devices),
                patch.object(nvidia_modeset, "PARAMETER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    pacman,
                    "installed_versions",
                    side_effect=CommandError("unread"),
                ),
                patch.object(nvidia_branches, "load_supported_gpus", return_value=[]),
                patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(gpu_install, "plan_from_options") as plan,
                patch.object(gpu_fallback, "fall_back") as fall_back,
            ):
                self.assertEqual(
                    gpu_install.install_with_pacman(args), term.EXIT_FAILED
                )
                plan.assert_not_called()
                self.assertEqual(fall_back.called, falls_back)


class TestInstallWithPamac(unittest.TestCase):
    def test_free_install_loads_no_nvidia_module(self):
        plan = gpu_plan.GpuPlan(nvidia=None, install=["mesa"])
        with (
            patch.object(privileged, "is_root", return_value=False),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(gpu_report, "describe_plan"),
            patch.object(pamac, "run", return_value=0),
            patch.object(privileged, "elevate", return_value=0) as elevate,
        ):
            args = argparse.Namespace(free=True, nvidia_branch=None)
            self.assertEqual(gpu_install.install_with_pamac(args), 0)
        elevate.assert_called_once_with(["gpu", "configure", "--no-load"])

    def test_free_install_refused_over_the_proprietary_driver(self):
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(pamac, "run") as pamac_run,
            patch.object(privileged, "elevate") as elevate,
        ):
            args = argparse.Namespace(free=True, nvidia_branch=None)
            self.assertEqual(gpu_install.install_with_pamac(args), term.EXIT_USAGE)
        pamac_run.assert_not_called()
        elevate.assert_not_called()

    def test_cmdline_free_install_loads_nothing(self):
        plan = gpu_plan.GpuPlan(nvidia=None)
        with (
            patch.object(privileged, "is_root", return_value=False),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(gpu_report, "describe_plan"),
            patch.object(running_system, "cmdline_args", return_value=["driver=free"]),
            patch.object(pamac, "run", return_value=0),
            patch.object(privileged, "elevate", return_value=0) as elevate,
        ):
            args = argparse.Namespace(free=False, from_cmdline=True, nvidia_branch=None)
            self.assertEqual(gpu_install.install_with_pamac(args), 0)
        elevate.assert_called_once_with(["gpu", "configure", "--no-load"])

    def test_nonfree_install_without_nvidia_loads_modules(self):
        plan = gpu_plan.GpuPlan(nvidia=None, install=["broadcom-wl"])
        with (
            patch.object(privileged, "is_root", return_value=False),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(gpu_report, "describe_plan"),
            patch.object(pamac, "run", return_value=0),
            patch.object(privileged, "elevate", return_value=0) as elevate,
        ):
            args = argparse.Namespace(free=False, nvidia_branch=None)
            self.assertEqual(gpu_install.install_with_pamac(args), 0)
        elevate.assert_called_once_with(["gpu", "configure"])


class TestRemove(unittest.TestCase):
    def _remove(self, installed, pamac_code=0):
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(pamac, "run", return_value=pamac_code) as pamac_run,
            patch.object(
                gpu_install, "_configure_as_root", return_value=0
            ) as configure,
            patch.object(term, "show"),
            patch.object(term, "show_error"),
        ):
            code = gpu_install.remove()
        return code, pamac_run, configure

    def test_remove_takes_prime_in_pamac(self):
        installed = {"nvidia-utils", "linux-big-nvidia-open", "nvidia-prime", "mesa"}
        code, pamac_run, configure = self._remove(installed)
        self.assertEqual(code, 0)
        pamac_run.assert_called_once_with(
            [
                "remove",
                "--no-orphans",
                "linux-big-nvidia-open",
                "nvidia-utils",
                "nvidia-prime",
            ]
        )
        # The package hook clears the files: no second password.
        configure.assert_not_called()

    def test_failed_removal_keeps_system_files(self):
        code, _pamac, configure = self._remove({"nvidia-utils"}, pamac_code=1)
        self.assertEqual(code, term.EXIT_FAILED)
        configure.assert_not_called()

    def test_nothing_to_remove_runs_nothing(self):
        code, pamac_run, configure = self._remove({"mesa", "nvidia-prime"})
        self.assertEqual(code, 0)
        pamac_run.assert_not_called()
        configure.assert_not_called()

    def test_live_remove_sets_up_after_pacman(self):
        """pacman runs with SETUP_FOLLOWS, so the package hook leaves the
        NVIDIA files and GPU mode to this program."""
        installed = {"nvidia-utils", "linux-big-nvidia-open", "mesa"}
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t)),
            patch.object(privileged, "is_root", return_value=True),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(pamac, "run") as pamac_run,
            patch.object(term, "run_shown", return_value=True) as run,
            patch.object(gpu_setup, "configure", return_value=0) as configure,
        ):
            self.assertEqual(gpu_install.remove(), 0)
        pamac_run.assert_not_called()
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["pacman", "-Rn", "--noconfirm"])
        self.assertEqual(sorted(command[3:]), ["linux-big-nvidia-open", "nvidia-utils"])
        configure.assert_called_once_with()

    def test_failure_tells_whether_packages_changed(self):
        before = {"nvidia-utils", "linux-big-nvidia-open", "mesa"}
        for after, changed in (
            (installed_list({"mesa"}), True),
            (installed_list(before), False),
            (CommandError("unread"), False),
        ):
            with (
                self.subTest(after=after),
                patch.object(
                    pacman,
                    "installed_versions",
                    side_effect=[installed_list(before), after],
                ),
                patch.object(
                    kernel_packages, "installed_kernels", return_value=["linux-big"]
                ),
                patch.object(pamac, "run", return_value=4),
                patch.object(term, "show_error") as error,
            ):
                self.assertEqual(gpu_install.remove(), term.EXIT_FAILED)
            message = gpu_cli._(
                "Pamac installed or removed packages, but a later step failed."
            )
            self.assertEqual(error.call_args.args[0] == message, changed)
