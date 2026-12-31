"""core.gpu_install: from one NVIDIA branch to another, or to nouveau."""

import argparse
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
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
    initramfs,
    kernel_packages,
    nvidia_branches,
    pacman,
    pamac,
    pci,
    privileged,
    running_system,
    term,
)
from core.pci import PciDevice
from gpu_fakes import VGA
from package_fakes import installed_list


class TestBranchSwitching(unittest.TestCase):
    KERNELS = ("linux-big", "linux-xanmod")

    def _plan(self, branch="580xx", install=None):
        choice = nvidia_branches.NvidiaChoice(branch=branch)
        return gpu_plan.GpuPlan(
            nvidia=choice,
            kernels=self.KERNELS,
            install=install
            or [
                "nvidia-580xx-utils",
                "nvidia-580xx-settings",
                "linux-big-nvidia-580xx",
                "linux-xanmod-nvidia-580xx",
            ],
        )

    def test_another_branch_is_replaced(self):
        installed = {
            "nvidia-utils",
            "nvidia-settings",
            "lib32-nvidia-utils",
            "linux-big-nvidia-open",
            "linux-xanmod-nvidia-open",
            "linux-firmware-nvidia",  # not a module of any kernel
            "nvidia-prime",
            "mesa",
        }
        self.assertEqual(
            gpu_plan.packages_to_replace(self._plan(), installed, self.KERNELS),
            [
                "lib32-nvidia-utils",
                "linux-big-nvidia-open",
                "linux-xanmod-nvidia-open",
                "nvidia-settings",
                "nvidia-utils",
            ],
        )

    def test_other_module_flavor_is_replaced(self):
        plan = self._plan(
            "current",
            ["nvidia-utils", "linux-big-nvidia-open", "linux-xanmod-nvidia-open"],
        )
        installed = {"nvidia-utils", "linux-big-nvidia", "linux-xanmod-nvidia"}
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, installed, self.KERNELS),
            ["linux-big-nvidia", "linux-xanmod-nvidia"],
        )

    def test_right_or_free_driver_is_kept(self):
        plan = self._plan()
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, set(plan.install), self.KERNELS),
            [],
        )
        self.assertEqual(
            gpu_plan.packages_to_replace(
                gpu_plan.GpuPlan(), {"nvidia-utils"}, self.KERNELS
            ),
            [],
        )

    def test_live_nouveau_takes_card_with_modesetting(self):
        """A live boot with nouveau.modeset=0 (the proprietary entry) left
        nouveau loaded without a card: the plan that keeps it must bind it,
        with modesetting, before the display manager starts."""
        unbound = [PciDevice("0000:01:00.0", "10de", "1004", VGA)]
        bound = [PciDevice("0000:01:00.0", "10de", "1004", VGA, driver="nouveau")]
        plan = gpu_plan.GpuPlan(nvidia=nvidia_branches.NvidiaChoice(branch=None))
        for after, expected in ((bound, 0), (unbound, term.EXIT_FAILED)):
            commands = []
            args = argparse.Namespace(
                root=None, pmconfig=None, nvidia_branch=None, no_load=False
            )
            with (
                TemporaryDirectory() as t,
                patch.object(running_system, "LIVE_MARKER", Path(t)),
                patch.object(gpu_install, "plan_from_options", return_value=plan),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(pci, "scan_pci", side_effect=[unbound, after, after]),
                patch.object(
                    running_system, "cmdline_args", return_value=["nouveau.modeset=0"]
                ),
                patch.object(gpu_setup, "_integrated_mode", return_value=False),
                patch.object(gpu_fallback, "clear_persisted", return_value=[]),
                patch.object(gpu_fallback, "record") as record,
                patch.object(gpu_fallback, "settle"),
                patch.object(term, "show"),
                patch.object(term, "show_error"),
                patch.object(
                    term,
                    "run_shown",
                    side_effect=lambda c, commands=commands, **_env: (
                        commands.append(c) or True
                    ),
                ),
            ):
                code = gpu_install.install_with_pacman(args)
            with self.subTest(bound=after is bound):
                self.assertEqual(code, expected)
                self.assertEqual(commands[-1], ["modprobe", "nouveau", "modeset=1"])
                # No driver failed: the installer keeps its nonfree default.
                record.assert_not_called()

    def test_live_nouveau_kept_out_on_purpose(self):
        plan = gpu_plan.GpuPlan(nvidia=nvidia_branches.NvidiaChoice(branch=None))
        for argument in ("nomodeset", "module_blacklist=nouveau"):
            with self.subTest(argument):
                with (
                    patch.object(
                        running_system, "cmdline_args", return_value=[argument]
                    ),
                    patch.object(gpu_setup, "_integrated_mode", return_value=False),
                    patch.object(
                        gpu_fallback, "let_nvidia_try_again", return_value=True
                    ),
                    patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                    patch.object(pci, "scan_pci", return_value=[]),
                    patch.object(term, "run_shown") as run,
                ):
                    self.assertTrue(gpu_setup.set_up(plan, Path("/")))
                run.assert_not_called()

    def test_no_load_changes_only_the_disk(self):
        """Inside a chroot of another system (biglinux-grub-restore), / is
        that system, while modprobe would reach the rescue system's kernel."""
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "livefs-pkgs.txt"),
            patch.object(privileged, "is_root", return_value=True),
            patch.object(gpu_install, "install_with_pamac") as pamac_run,
            patch.object(
                gpu_install, "install_with_pacman", return_value=0
            ) as with_pacman,
        ):
            args = argparse.Namespace(
                gpu_action="install",
                argv=["gpu", "install", "--no-load"],
                root=None,
                pmconfig=None,
                no_load=True,
            )
            gpu_cli.run(args)
        pamac_run.assert_not_called()  # no Pamac daemon in a chroot, and as root
        with_pacman.assert_called_once_with(args)

        commands, plan = [], self._plan()
        plan.load = [["modprobe", "nvidia_drm"]]
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "livefs-pkgs.txt"),
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(gpu_fallback, "clear_persisted", return_value=[]),
            patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
            patch.object(term, "show"),
            patch.object(
                term,
                "run_shown",
                side_effect=lambda c, commands=commands, **_env: (
                    commands.append(c) or True
                ),
            ),
        ):
            code = gpu_install.install_with_pacman(args)
        self.assertEqual(code, 0)
        self.assertEqual(
            [c[:2] for c in commands],
            [["pacman", "-Sw"], ["pacman", "-Rdd"], ["pacman", "-S"]],
        )

    def _install(self, plan, installed, results, root=None):
        args = argparse.Namespace(
            root=root, pmconfig=None, nvidia_branch="580xx", no_load=False
        )
        with (
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(gpu_fallback, "let_nvidia_try_again", return_value=True),
            patch.object(gpu_fallback, "verify_nvidia", return_value=True),
            patch.object(gpu_fallback, "fall_back", return_value=True),
            patch.object(gpu_setup, "_integrated_mode", return_value=False),
            patch.object(running_system, "in_chroot", return_value=True),
            patch.object(subprocess, "run") as run,
        ):
            run.side_effect = [
                type("R", (), {"returncode": code})() for code in results
            ]
            code = gpu_install.install_with_pacman(args)
        return code, [c.args[0] for c in run.call_args_list]

    def test_swap_removes_without_deps_then_installs(self):
        code, commands = self._install(self._plan(), {"nvidia-utils"}, [0, 0, 0])
        self.assertEqual(code, 0)
        # The new branch is downloaded before the old one goes
        self.assertEqual(commands[0][:2], ["pacman", "-Sw"])
        self.assertEqual(commands[1], ["pacman", "-Rdd", "--noconfirm", "nvidia-utils"])
        self.assertEqual(commands[2][:2], ["pacman", "-S"])

    def test_failed_step_stops_the_swap(self):
        # The old branch goes only once the new one is at hand.
        for results, steps in (([1], ["-Sw"]), ([0, 1], ["-Sw", "-Rdd"])):
            with patch.object(gpu_install, "_fall_back_if_driverless"):
                code, commands = self._install(self._plan(), {"nvidia-utils"}, results)
            with self.subTest(results=results):
                self.assertEqual(code, term.EXIT_FAILED)
                self.assertEqual([c[1] for c in commands], steps)

    def test_failed_install_restores_the_previous_driver(self):
        code, commands = self._install(self._plan(), {"nvidia-utils"}, [0, 0, 1, 0])
        self.assertEqual(code, term.EXIT_FAILED)
        self.assertEqual(commands[3][-1], "nvidia-utils")
        self.assertEqual(commands[3][:2], ["pacman", "-S"])

    def test_failed_restore_reported(self):
        with (
            patch.object(gpu_install, "_fall_back_if_driverless") as fall_back,
            patch.object(term, "show_error") as error,
        ):
            code, commands = self._install(self._plan(), {"nvidia-utils"}, [0, 0, 1, 1])
        self.assertEqual((code, len(commands)), (term.EXIT_FAILED, 4))
        self.assertIn("nvidia-utils", error.call_args.args[0])
        fall_back.assert_called_once()

    def test_unavailable_driver_stops_the_swap(self):
        plan = self._plan()
        plan.unavailable = ["linux-xanmod-nvidia-580xx"]
        code, commands = self._install(plan, {"nvidia-utils"}, [])
        self.assertEqual(code, term.EXIT_FAILED)
        self.assertEqual(commands, [])

    def _install_with_pamac(self, plan, installed, pamac_code=0):
        args = argparse.Namespace(
            root=None, pmconfig=None, nvidia_branch="580xx", no_load=False
        )
        with (
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(pamac, "run", return_value=pamac_code) as pamac_run,
            patch.object(
                gpu_install, "_configure_as_root", return_value=0
            ) as configure,
            patch.object(gpu_report, "describe_plan"),
            patch.object(term, "show_error"),
            patch.object(subprocess, "run") as run,
        ):
            code = gpu_install.install_with_pamac(args)
        run.assert_not_called()  # no pacman on an installed system
        return code, pamac_run, configure

    def test_branch_swap_is_one_transaction(self):
        plan = self._plan()
        code, pamac_run, configure = self._install_with_pamac(plan, {"nvidia-utils"})
        self.assertEqual(code, 0)
        pamac_run.assert_called_once_with(
            ["install", *plan.install, "--remove", "nvidia-utils"]
        )
        configure.assert_called_once()

    def test_pamac_failure_leaves_the_system_files(self):
        code, _pamac, configure = self._install_with_pamac(
            self._plan(), {"nvidia-utils"}, pamac_code=1
        )
        self.assertEqual(code, term.EXIT_FAILED)
        configure.assert_not_called()

    def test_incomplete_driver_never_reaches_pamac(self):
        plan = self._plan()
        plan.unavailable = ["linux-xanmod-nvidia-580xx"]
        code, pamac_run, configure = self._install_with_pamac(plan, {"nvidia-utils"})
        self.assertEqual(code, term.EXIT_FAILED)
        pamac_run.assert_not_called()
        configure.assert_not_called()

    def test_plan_json_names_install_and_replace(self):
        plan = self._plan()
        plan.services = ["switcheroo-control.service"]
        args = argparse.Namespace(
            gpu_action="plan", json=True, root=None, pmconfig=None, no_load=False
        )
        out = io.StringIO()
        with (
            patch.object(gpu_install, "plan_from_options", return_value=plan),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            redirect_stdout(out),
        ):
            self.assertEqual(gpu_cli.run(args), 0)
        info = json.loads(out.getvalue())
        self.assertEqual(info["install"], plan.install)
        self.assertEqual(info["replace"], ["nvidia-utils"])
        self.assertEqual(info["missing"], [])
        self.assertEqual(info["services"], ["switcheroo-control.service"])
