"""core.gpu_drivers: the interface's view of graphics drivers, without mhwd."""

import json
import subprocess
import unittest
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from core import (
    gpu_drivers,
    kernel_packages,
    pamac_window,
    privileged,
    root_command,
    running_system,
)
from core.gpu_drivers import VideoDriver, list_video_drivers
from core.nvidia_branches import NvidiaChip
from core.operation import Operation
from core.pci import PciDevice
from core.subprocess_env import CommandError
from package_fakes import installed_list

VGA = 0x030000
INTEL = PciDevice("0000:00:02.0", "8086", "a7a0", VGA, boot_vga=True)
ADA = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
PASCAL = PciDevice("0000:01:00.0", "10de", "1c03", VGA)
CHIPS = {
    "28a0": NvidiaChip(
        "28a0", "RTX 4060", None, frozenset({"kernelopen", "runtimepm"})
    ),
    "1c03": NvidiaChip("1c03", "GTX 1060", "580.xx", frozenset()),
}


def by_name(drivers):
    return {d.name: d for d in drivers}


class TestList(unittest.TestCase):
    def test_names_match_what_the_interface_knows(self):
        drivers = by_name(list_video_drivers([INTEL, ADA], CHIPS, set(), None))
        self.assertEqual(
            sorted(drivers),
            ["video-nvidia", "video-nvidia-470xx", "video-nvidia-580xx"],
        )
        self.assertTrue(all(d.is_nvidia for d in drivers.values()))

    def test_recommended_and_compatible_follow_nvidia_data(self):
        ada = by_name(list_video_drivers([INTEL, ADA], CHIPS, set(), None))
        self.assertTrue(ada["video-nvidia"].recommended)
        self.assertTrue(ada["video-nvidia-580xx"].compatible)
        self.assertFalse(ada["video-nvidia-470xx"].compatible)
        pascal = by_name(list_video_drivers([PASCAL], CHIPS, set(), None))
        self.assertTrue(pascal["video-nvidia-580xx"].recommended)
        self.assertFalse(pascal["video-nvidia"].compatible)
        # Pascal only runs the proprietary module.
        self.assertEqual(pascal["video-nvidia-580xx"].module, "nvidia-580xx")

    def test_installed_and_version(self):
        drivers = by_name(
            list_video_drivers(
                [ADA],
                CHIPS,
                {"nvidia-580xx-utils"},
                None,
                {"nvidia-580xx-utils": "580.178.04"},
            )
        )
        self.assertTrue(drivers["video-nvidia-580xx"].installed)
        self.assertEqual(drivers["video-nvidia-580xx"].version, "580.178.04")
        self.assertFalse(drivers["video-nvidia"].installed)

    def test_no_nvidia_no_nvidia_entries(self):
        self.assertEqual(list_video_drivers([INTEL], CHIPS, set(), None), [])

    def test_virtual_machine_entry(self):
        drivers = list_video_drivers(
            [PciDevice("x", "80ee", "beef", VGA)],
            CHIPS,
            {"virtualbox-guest-utils"},
            "oracle",
        )
        [vm] = drivers
        self.assertEqual(vm.name, gpu_drivers.VM_DRIVER)
        self.assertTrue(vm.installed and not vm.is_nvidia)
        self.assertEqual(vm.packages, ("virtualbox-guest-utils",))


# What `gpu plan --json --nvidia-branch 580xx` gives over the current branch.
PLAN = {
    "install": ["nvidia-580xx-utils", "linux-big-nvidia-580xx"],
    "replace": ["nvidia-utils", "linux-big-nvidia-open"],
    "missing": [],
    "services": [],
}


PRESENT = {"nvidia-utils", "linux-big-nvidia-open", "nvidia-prime"}


class TestCompiledModule(unittest.TestCase):
    def test_kernel_without_module_compiles_it(self):
        repositories = {"linux-big-nvidia-580xx", "linux612-nvidia-580xx-open"}
        for kernels, compiled in (
            (["linux-big"], False),
            (["linux-big", "linux612"], True),
        ):
            with self.subTest(kernels=kernels):
                self.assertIs(
                    gpu_drivers.compiles_module("nvidia-580xx", kernels, repositories),
                    compiled,
                )


class TestActions(unittest.TestCase):
    """The interface's video actions: one Pamac transaction, whose package hook
    does what needs root."""

    NVIDIA = VideoDriver(name="video-nvidia", branch="current")
    NVIDIA_580 = VideoDriver(name="video-nvidia-580xx", branch="580xx")
    GUEST_TOOLS = VideoDriver(name=gpu_drivers.VM_DRIVER, packages=("open-vm-tools",))

    def _run(
        self,
        action,
        driver,
        plan=PLAN,
        plan_code=0,
        pamac_code=0,
        live=False,
        installed=PRESENT,
        hook_failed=False,
    ):
        """The commands *action* ran, those as root, and the operation."""
        commands, as_root, ended = [], [], []

        def run(command, **_options):
            commands.append(command)
            if "plan" in command:
                return subprocess.CompletedProcess(
                    command,
                    plan_code,
                    json.dumps(plan),
                    "no NVIDIA GPU in this machine\n",
                )
            return subprocess.CompletedProcess(command, pamac_code)

        def run_as_root(_operation, command):
            as_root.append(command)
            return True

        operation = Operation(
            lambda _text: None, lambda _line: None, lambda *result: ended.append(result)
        )
        with (
            TemporaryDirectory() as t,
            patch.object(
                running_system,
                "LIVE_MARKER",
                Path(t) / ("livefs" if live else "none"),
            ),
            patch.object(gpu_drivers.subprocess, "run", side_effect=run),
            patch.object(
                pamac_window.shutil, "which", return_value="/usr/bin/pamac-installer"
            ),
            patch.object(privileged, "is_root", return_value=False),
            patch.object(root_command, "run", side_effect=run_as_root),
            patch.object(
                gpu_drivers.pacman, "installed_versions", side_effect=[installed]
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(gpu_drivers.gpu_fallback, "persisted_reason") as persisted,
            patch.object(gpu_drivers.initramfs, "REBUILD_OWED", Path(t) / "owed"),
        ):
            persisted.return_value = None
            if hook_failed:
                (Path(t) / "owed").touch()
            if live:
                (Path(t) / "livefs").touch()
            operation.run(partial(action, driver=driver))
        return commands, as_root, ended[0]

    def test_install_asks_for_one_password(self):
        commands, as_root, ended = self._run(
            gpu_drivers.install_driver, self.NVIDIA_580
        )
        self.assertEqual(
            commands[0][1:], ["gpu", "plan", "--json", "--nvidia-branch", "580xx"]
        )
        self.assertEqual(
            commands[1],
            [
                "/usr/bin/pamac-installer",
                "nvidia-580xx-utils",
                "linux-big-nvidia-580xx",
                "--remove",
                "nvidia-utils",
                "linux-big-nvidia-open",
            ],
        )
        self.assertEqual((as_root, ended), ([], (True, "")))

    def test_guest_tools_bring_no_other_driver(self):
        """A virtual machine may have an NVIDIA card handed to it."""
        commands, as_root, ended = self._run(
            gpu_drivers.install_driver, self.GUEST_TOOLS
        )
        self.assertEqual(commands, [["/usr/bin/pamac-installer", "open-vm-tools"]])
        self.assertEqual((as_root, ended), ([], (True, "")))

    def test_failed_package_hook_is_finished(self):
        """Pamac's transaction succeeds even when mkinitcpio fails in the hook."""
        for action in (gpu_drivers.install_driver, gpu_drivers.remove_driver):
            _commands, as_root, ended = self._run(action, self.NVIDIA, hook_failed=True)
            with self.subTest(action.__name__):
                self.assertEqual(
                    as_root, [["pkexec", privileged.CLI_BIN, "gpu", "configure"]]
                )
                self.assertEqual(ended, (True, ""))

    def test_failed_configure_says_how_to_finish(self):
        operation = Mock()
        plan = {"install": [], "replace": ["nvidia-470xx-utils"], "missing": []}
        with (
            patch.object(gpu_drivers, "_plan", return_value=plan),
            patch.object(pamac_window, "apply", return_value=True),
            patch.object(
                gpu_drivers.gpu_fallback, "persisted_reason", return_value="failed"
            ),
            patch.object(root_command, "run", return_value=False),
        ):
            gpu_drivers.repair_driver(operation, self.NVIDIA)
        self.assertIn("gpu configure", operation.fail.call_args.args[0])

    def test_incomplete_driver_never_reaches_pamac(self):
        plan = {**PLAN, "missing": ["linux-big-nvidia-open"]}
        commands, as_root, (succeeded, failure) = self._run(
            gpu_drivers.install_driver, self.NVIDIA, plan=plan
        )
        self.assertEqual((len(commands), as_root, succeeded), (1, [], False))
        self.assertIn("linux-big-nvidia-open", failure)

    def test_refused_plan_shows_why(self):
        commands, _as_root, (succeeded, failure) = self._run(
            gpu_drivers.install_driver, self.NVIDIA, plan_code=2
        )
        self.assertEqual((len(commands), succeeded), (1, False))
        self.assertIn("no NVIDIA GPU", failure)

    def test_live_media_keep_pacman(self):
        for action, driver, request in (
            (
                gpu_drivers.install_driver,
                self.NVIDIA_580,
                ["install", "--nvidia-branch", "580xx"],
            ),
            (gpu_drivers.install_driver, self.GUEST_TOOLS, ["install", "--free"]),
            (gpu_drivers.remove_driver, self.NVIDIA_580, ["remove"]),
        ):
            commands, as_root, _ended = self._run(action, driver, live=True)
            with self.subTest(request=request):
                self.assertEqual(commands, [])
                command = ["pkexec", privileged.CLI_BIN, "gpu", *request]
                self.assertEqual(as_root, [command])

    def test_drivers_have_names_people_read(self):
        _ = gpu_drivers._
        for driver, name in (
            (self.NVIDIA, _("NVIDIA driver")),
            (self.NVIDIA_580, _("NVIDIA {} driver").format("580xx")),
            (
                self.GUEST_TOOLS,
                _("Virtual machine guest tools"),
            ),
        ):
            self.assertEqual(driver.display_name, name)

    def test_remove_nvidia_in_pamac_alone(self):
        commands, as_root, _ended = self._run(gpu_drivers.remove_driver, self.NVIDIA)
        self.assertEqual(
            commands,
            [
                [
                    "/usr/bin/pamac-installer",
                    "--remove",
                    "linux-big-nvidia-open",
                    "nvidia-utils",
                    "nvidia-prime",
                ]
            ],
        )
        # The package hook clears the files: no second password.
        self.assertEqual(as_root, [])

    def test_unread_packages_fail_the_removal(self):
        with self.assertLogs(level="ERROR"):
            commands, _as_root, ended = self._run(
                gpu_drivers.remove_driver, self.NVIDIA, installed=CommandError("unread")
            )
        self.assertEqual((commands, ended), ([], (False, "unread")))

    def test_vm_tools_leave_through_pamac(self):
        commands, as_root, ended = self._run(
            gpu_drivers.remove_driver, self.GUEST_TOOLS
        )
        self.assertEqual(
            commands, [["/usr/bin/pamac-installer", "--remove", "open-vm-tools"]]
        )
        self.assertEqual((as_root, ended), ([], (True, "")))

    def test_repair_installs_absent_reinstalls_present(self):
        packages = ["nvidia-utils", "linux-big73-nvidia-open"]
        other_branch = ["opencl-nvidia-580xx"]

        def url(name):
            return f"https://mirror.test/{name}-1-x86_64.pkg.tar.zst"

        def offered(names):
            return {
                name: gpu_drivers.pacman.PackageFile("1-1", url(name)) for name in names
            }

        again = [url(name) for name in packages]
        # installed, to replace, kept nouveau fallback
        # -> Pamac's packages, gpu configure
        for installed, replace, kept, wanted, configure in (
            (set(packages), [], None, again, False),
            (set(packages), [], "display failed", again, True),
            (set(packages), other_branch, None, again, False),
            (
                {"nvidia-utils"},
                [],
                None,
                ["linux-big73-nvidia-open", url("nvidia-utils")],
                False,
            ),
            ({"mesa"}, [], None, packages, False),
        ):
            plan = {"install": packages, "replace": replace, "missing": []}
            driver = VideoDriver(
                "video-nvidia", branch="current", installed="nvidia-utils" in installed
            )
            with (
                self.subTest(installed=sorted(installed), replace=replace, kept=kept),
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(gpu_drivers, "_plan", return_value=plan),
                patch.object(
                    gpu_drivers.pacman,
                    "installed_versions",
                    return_value=installed_list(installed),
                ),
                patch.object(
                    gpu_drivers.gpu_fallback, "persisted_reason", return_value=kept
                ),
                patch.object(gpu_drivers.initramfs, "REBUILD_OWED", Path("/none")),
                patch.object(
                    gpu_drivers.pacman, "repository_files", side_effect=offered
                ) as repository_files,
                patch.object(pamac_window, "apply", return_value=True) as apply,
                patch.object(root_command, "run", return_value=True) as as_root,
            ):
                self.assertTrue(gpu_drivers.repair_driver(Mock(), driver))
                self.assertEqual(
                    apply.call_args.kwargs, {"install": wanted, "remove": replace}
                )
                self.assertEqual(as_root.called, configure)
                # pacman -Sp lists nothing without a target.
                self.assertEqual(
                    repository_files.called, not installed.isdisjoint(packages)
                )

    def test_unread_packages_list_no_driver(self):
        with (
            patch.object(
                gpu_drivers.pacman,
                "installed_versions",
                side_effect=CommandError("unread"),
            ),
            self.assertRaises(CommandError),
        ):
            gpu_drivers.get_video_drivers()

    def test_repository_files_at_installed_version(self):
        cached = "/var/cache/pacman/pkg/nvidia-utils-620.70.06-2-x86_64.pkg.tar.zst"
        remote = "https://mirror.test/nvidia-utils-620.70.06-2-x86_64.pkg.tar.zst"
        plain = remote.replace("https", "http")
        installed = {"nvidia-utils": "620.70.06-2"}
        for version, location, expected in (
            ("620.70.06-2", cached, [cached]),
            ("620.70.06-2", remote, [remote]),
            ("620.70.06-2", plain, [plain]),
            ("620.80.01-1", remote, None),
            ("620.70.06-2", "--root=/tmp/x", None),
            (None, None, None),
        ):
            offered = (
                {"nvidia-utils": gpu_drivers.pacman.PackageFile(version, location)}
                if version
                else {}
            )
            operation = Mock()
            with (
                patch.object(
                    gpu_drivers.pacman, "repository_files", return_value=offered
                ),
                self.subTest(version=version, location=location),
            ):
                files = gpu_drivers._repository_files(
                    operation, ["nvidia-utils"], installed
                )
                self.assertEqual(files, expected)
                self.assertEqual(operation.fail.called, expected is None)
