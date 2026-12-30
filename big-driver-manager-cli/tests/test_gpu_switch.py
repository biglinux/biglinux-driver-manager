"""core.gpu_install: from one NVIDIA branch to another, or to nouveau."""

import argparse
import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar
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
    system_files,
    term,
)
from core.pci import PciDevice
from core.subprocess_env import CommandError
from gpu_fakes import VGA
from package_fakes import installed_list


class TestBranchSwitching(unittest.TestCase):
    KERNELS = ("linux-big", "linux-xanmod")
    INSTALLED_470XX = frozenset(
        {
            "nvidia-470xx-utils",
            "linux-big-nvidia-470xx",
            "linux-xanmod-nvidia-470xx",
            "nvidia-prime",
            "mesa",
        }
    )
    REMOVED_470XX = (
        "linux-big-nvidia-470xx",
        "linux-xanmod-nvidia-470xx",
        "nvidia-470xx-utils",
        "nvidia-prime",
    )
    # Who needs what, for pacman's dry run: the branch's OpenCL packages and
    # nvidia-prime; CUDA, no part of the branch, only where a test adds it.
    REQUIRED_BY: ClassVar[dict[str, set[str]]] = {
        "nvidia-470xx-utils": {"opencl-nvidia-470xx", "nvidia-prime"},
        "opencl-nvidia-470xx": {"lib32-opencl-nvidia-470xx"},
    }
    DEPENDENTS_470XX = ("opencl-nvidia-470xx", "lib32-opencl-nvidia-470xx")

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
            (
                [
                    "lib32-nvidia-utils",
                    "linux-big-nvidia-open",
                    "linux-xanmod-nvidia-open",
                    "nvidia-settings",
                    "nvidia-utils",
                ],
                set(),
            ),
        )

    def test_other_module_flavor_is_replaced(self):
        plan = self._plan(
            "current",
            ["nvidia-utils", "linux-big-nvidia-open", "linux-xanmod-nvidia-open"],
        )
        installed = {"nvidia-utils", "linux-big-nvidia", "linux-xanmod-nvidia"}
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, installed, self.KERNELS),
            (["linux-big-nvidia", "linux-xanmod-nvidia"], set()),
        )

    def test_right_or_free_driver_is_kept(self):
        plan = self._plan()
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, set(plan.install), self.KERNELS),
            ([], set()),
        )
        self.assertEqual(
            gpu_plan.packages_to_replace(
                gpu_plan.GpuPlan(), {"nvidia-utils"}, self.KERNELS
            ),
            ([], set()),
        )

    def _nouveau_plan(self, install=()):
        """A 470xx-only GPU on a desktop without an X11 session."""

        choice = nvidia_branches.NvidiaChoice(
            branch=None, compatible=["470xx"], declined="470xx"
        )
        return gpu_plan.GpuPlan(
            nvidia=choice, kernels=self.KERNELS, install=list(install)
        )

    def _removal_breaks(self, extra=None):
        """pacman -Rp: what removing ``packages`` leaves without a dependency."""
        required_by = {**self.REQUIRED_BY, **(extra or {})}

        def removal_breaks(packages, root=None):
            needing = set().union(*(required_by.get(p, set()) for p in packages))
            return needing - set(packages)

        return patch.object(pacman, "removal_breaks", side_effect=removal_breaks)

    def test_nouveau_plan_replaces_driver_and_dependents(self):
        with self._removal_breaks() as removal_breaks:
            replaced, blocked = gpu_plan.packages_to_replace(
                self._nouveau_plan(),
                set(self.INSTALLED_470XX),
                self.KERNELS,
                Path("/mnt"),
            )
        self.assertEqual(replaced, [*self.REMOVED_470XX, *self.DEPENDENTS_470XX])
        self.assertEqual(blocked, set())
        # The target's own packages, not the running system's.
        self.assertEqual(
            {c.args[1] for c in removal_breaks.call_args_list}, {Path("/mnt")}
        )

    def test_nouveau_plan_removes_driver_and_files(self):
        with TemporaryDirectory() as t:
            # The installer's target, from live media.
            root = Path(t)
            live = root / "livefs-pkgs.txt"
            live.touch()
            system_files.write_files({gpu_plan.NVIDIA_MODULES_LOAD: "nvidia\n"}, root)
            with (
                patch.object(running_system, "LIVE_MARKER", live),
                self._removal_breaks(),
            ):
                code, commands = self._install(
                    self._nouveau_plan(), set(self.INSTALLED_470XX), [0], root=root
                )
            self.assertFalse((root / gpu_plan.NVIDIA_MODULES_LOAD).exists())
        self.assertEqual(code, 0)
        # No -s: a kernel installed as a dependency of its module package
        # would go with it.
        self.assertEqual(
            commands,
            [
                [
                    "pacman",
                    "-Rn",
                    "--noconfirm",
                    "--root",
                    t,
                    *self.REMOVED_470XX,
                    *self.DEPENDENTS_470XX,
                ]
            ],
        )

    def test_nouveau_plan_removes_through_pamac(self):
        for install in ([], ["switcheroo-control"]):
            with (
                self.subTest(install=install),
                self._removal_breaks() as removal_breaks,
            ):
                code, pamac_run, configure = self._install_with_pamac(
                    self._nouveau_plan(install), set(self.INSTALLED_470XX)
                )
                self.assertEqual(code, 0)
                # One dry run per round: the driver, OpenCL, its 32-bit
                # package; none repeated for the answer.
                self.assertEqual(removal_breaks.call_count, 3)
                # Pamac's own setting would remove unused dependencies too.
                request = [
                    "remove",
                    "--no-orphans",
                    *self.REMOVED_470XX,
                    *self.DEPENDENTS_470XX,
                ]
                if install:
                    request += ["--install", *install]
                pamac_run.assert_called_once_with(request)
                configure.assert_called_once()

    def test_nouveau_plan_stops_at_other_dependents(self):
        """CUDA needs the driver: pacman would refuse, Pamac remove it too."""
        cuda = {"nvidia-470xx-utils": {"opencl-nvidia-470xx", "nvidia-prime", "cuda"}}
        with self._removal_breaks(cuda), patch.object(term, "show_error") as error:
            code, commands = self._install(
                self._nouveau_plan(), set(self.INSTALLED_470XX), []
            )
            pamac_code, pamac_run, configure = self._install_with_pamac(
                self._nouveau_plan(), set(self.INSTALLED_470XX)
            )
        self.assertEqual((code, commands), (term.EXIT_FAILED, []))
        self.assertEqual(pamac_code, term.EXIT_FAILED)
        pamac_run.assert_not_called()
        configure.assert_not_called()
        self.assertIn("cuda", error.call_args.args[0])

    def test_live_nouveau_takes_card_with_modesetting(self):
        """A live boot with nouveau.modeset=0 (the proprietary entry) left
        nouveau loaded without a card: the plan that keeps it must bind it,
        with modesetting, before the display manager starts."""
        unbound = [PciDevice("0000:01:00.0", "10de", "1004", VGA)]
        bound = [PciDevice("0000:01:00.0", "10de", "1004", VGA, driver="nouveau")]
        for after, expected in ((bound, 0), (unbound, term.EXIT_FAILED)):
            commands = []
            args = argparse.Namespace(
                root=None, pmconfig=None, nvidia_branch=None, no_load=False
            )
            with (
                TemporaryDirectory() as t,
                patch.object(running_system, "LIVE_MARKER", Path(t)),
                patch.object(
                    gpu_install, "plan_from_options", return_value=self._nouveau_plan()
                ),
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
                patch.object(gpu_fallback, "record"),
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

        commands = []
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "livefs-pkgs.txt"),
            patch.object(
                gpu_install, "plan_from_options", return_value=self._nouveau_plan()
            ),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(self.INSTALLED_470XX),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(gpu_setup, "clean_up_nvidia", return_value=True) as clean_up,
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
            self._removal_breaks(),
        ):
            code = gpu_install.install_with_pacman(args)
        self.assertEqual(code, 0)
        self.assertEqual([c[:2] for c in commands], [["pacman", "-Rn"]])
        clean_up.assert_called_once()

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

    def test_plan_names_what_stops_the_switch(self):
        """What install would refuse shows in the plan: another package that
        needs the driver."""
        cuda = {"nvidia-470xx-utils": {"opencl-nvidia-470xx", "nvidia-prime", "cuda"}}
        out = io.StringIO()
        with self._removal_breaks(cuda):
            with redirect_stdout(out):
                self.assertEqual(self._plan_the_switch(), 0)
            code, pamac_run, _configure = self._install_with_pamac(
                self._nouveau_plan(), set(self.INSTALLED_470XX)
            )
        self.assertEqual(json.loads(out.getvalue())["blocked"], ["cuda"])
        self.assertEqual(code, term.EXIT_FAILED)
        pamac_run.assert_not_called()

    def test_unchecked_removal_stops_the_switch(self):
        unread = CommandError("unread")
        with patch.object(pacman, "removal_breaks", side_effect=unread):
            with self.assertRaises(CommandError):
                self._plan_the_switch()
            with self.assertRaises(CommandError):
                self._install_with_pamac(
                    self._nouveau_plan(), set(self.INSTALLED_470XX)
                )

    def _plan_the_switch(self):
        args = argparse.Namespace(
            gpu_action="plan", json=True, root=None, pmconfig=None, no_load=False
        )
        with (
            patch.object(
                gpu_install, "plan_from_options", return_value=self._nouveau_plan()
            ),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(self.INSTALLED_470XX),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
        ):
            return gpu_cli.run(args)
