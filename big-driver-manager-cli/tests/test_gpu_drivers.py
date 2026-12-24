"""core.gpu_drivers: the interface's view of video drivers, without mhwd."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core import gpu_drivers
from core.gpu import NvidiaChip, PciDevice
from core.gpu_drivers import GpuDriverManager, VideoDriver, list_video_drivers
from core.subprocess_env import CommandError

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
        self.assertTrue(
            all(d.is_nvidia and not d.free_driver for d in drivers.values())
        )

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
        self.assertTrue(vm.installed and vm.free_driver and not vm.is_nvidia)
        self.assertEqual(vm.packages, ("virtualbox-guest-utils",))


# What `gpu plan --json --nvidia-branch 580xx` gives over the current branch.
PLAN = {
    "install": ["nvidia-580xx-utils", "linux-big-nvidia-580xx"],
    "replace": ["nvidia-utils", "linux-big-nvidia-open"],
    "missing": [],
    "services": [],
}


PRESENT = {"nvidia-utils", "linux-big-nvidia-open", "nvidia-prime"}


class TestActions(unittest.TestCase):
    """The interface's video actions: one Pamac transaction from the command
    line's plan, then ``gpu configure`` as root."""

    def _run(
        self,
        method,
        driver,
        plan=PLAN,
        plan_code=0,
        pamac_code=0,
        live=False,
        installed=PRESENT,
    ):
        import json
        import subprocess
        from tempfile import TemporaryDirectory

        from core import base_manager, gpu, privileged

        manager = GpuDriverManager()
        manager._thread_launcher = lambda target, args: target(*args)
        completed = []
        commands = []

        def run(cmd, **_kwargs):
            commands.append(cmd)
            if "plan" in cmd:
                return subprocess.CompletedProcess(
                    cmd, plan_code, json.dumps(plan), "no NVIDIA GPU in this machine\n"
                )
            return subprocess.CompletedProcess(cmd, pamac_code)

        with (
            TemporaryDirectory() as t,
            patch.object(
                gpu_drivers.gpu_cli,
                "LIVE_MARKER",
                gpu.Path(t) / ("livefs" if live else "none"),
            ),
            patch.object(gpu_drivers.subprocess, "run", side_effect=run),
            patch.object(base_manager.subprocess, "run", side_effect=run),
            patch.object(
                base_manager.shutil, "which", return_value="/usr/bin/pamac-installer"
            ),
            patch.object(privileged, "is_root", return_value=False),
            patch.object(manager, "_run_command") as root_request,
            patch.object(manager, "run_cli_command") as live_request,
            patch.object(
                gpu_drivers.gpu,
                "installed_packages",
                return_value=installed,
            ),
            patch.object(
                gpu_drivers.gpu, "installed_kernels", return_value=["linux-big"]
            ),
        ):
            if live:
                (gpu.Path(t) / "livefs").touch()
            getattr(manager, method)(driver, complete_callback=completed.append)
        return manager, commands, root_request, live_request, completed

    def test_install_runs_pamac_then_configure(self):
        driver = VideoDriver(name="video-nvidia-580xx", branch="580xx")
        for method in ("install_driver", "switch_driver"):
            with self.subTest(method=method):
                _manager, commands, root_request, _live, _done = self._run(
                    method, driver
                )
                self.assertEqual(
                    commands[0][1:],
                    ["gpu", "plan", "--json", "--nvidia-branch", "580xx"],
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
                self.assertEqual(root_request.call_args.args[0][0::2][:1], ["pkexec"])
                self.assertEqual(
                    root_request.call_args.args[0][2:], ["gpu", "configure"]
                )

    def test_unapplied_pamac_skips_configure(self):
        driver = VideoDriver(name="video-nvidia", branch="current")
        manager, _commands, root_request, _live, completed = self._run(
            "install_driver", driver, pamac_code=1
        )
        root_request.assert_not_called()
        self.assertEqual(completed, [False])
        self.assertIn("Pamac", manager.last_error_hint)

    def test_incomplete_driver_never_reaches_pamac(self):
        driver = VideoDriver(name="video-nvidia", branch="current")
        plan = {**PLAN, "missing": ["linux-big-nvidia-open"]}
        manager, commands, root_request, _live, completed = self._run(
            "install_driver", driver, plan=plan
        )
        self.assertEqual(len(commands), 1)
        root_request.assert_not_called()
        self.assertEqual(completed, [False])
        self.assertIn("linux-big-nvidia-open", manager.last_error_hint)

    def test_refused_plan_shows_why(self):
        driver = VideoDriver(name="video-nvidia", branch="current")
        manager, commands, _root, _live, completed = self._run(
            "install_driver", driver, plan_code=2
        )
        self.assertEqual(len(commands), 1)
        self.assertEqual(completed, [False])
        self.assertIn("no NVIDIA GPU", manager.last_error_hint)

    def test_live_media_keep_the_pacman_install(self):
        driver = VideoDriver(name="video-nvidia-580xx", branch="580xx")
        _manager, commands, _root, live_request, _done = self._run(
            "install_driver", driver, live=True
        )
        self.assertEqual(commands, [])
        self.assertEqual(
            live_request.call_args.args[0],
            ["gpu", "install", "--nvidia-branch", "580xx"],
        )

    def test_live_media_keep_the_pacman_removal(self):
        driver = VideoDriver(name="video-nvidia", branch="current")
        _manager, commands, _root, live_request, _done = self._run(
            "remove_driver", driver, live=True
        )
        self.assertEqual(commands, [])
        self.assertEqual(live_request.call_args.args[0], ["gpu", "remove"])
        # Named for the progress dialog, never the untranslated "Operation".
        _ = gpu_drivers._
        self.assertEqual(
            live_request.call_args.args[4], _("Removing {}").format(_("NVIDIA driver"))
        )

    def test_drivers_have_names_people_read(self):
        _ = gpu_drivers._
        for driver, name in (
            (VideoDriver(name="video-nvidia", branch="current"), _("NVIDIA driver")),
            (
                VideoDriver(name="video-nvidia-580xx", branch="580xx"),
                _("NVIDIA {} driver").format("580xx"),
            ),
            (
                VideoDriver(name="video-virtualmachine"),
                _("Virtual machine guest tools"),
            ),
        ):
            self.assertEqual(driver.display_name, name)

    def test_remove_nvidia_in_pamac_alone(self):
        driver = VideoDriver(name="video-nvidia", branch="current")
        _manager, commands, root_request, _live, _done = self._run(
            "remove_driver", driver
        )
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
        root_request.assert_not_called()

    def test_unread_packages_fail_the_removal(self):
        driver = VideoDriver(name="video-nvidia", branch="current")
        manager, commands, _root, _live, completed = self._run(
            "remove_driver", driver, installed=set()
        )
        self.assertEqual((commands, completed), ([], [False]))
        self.assertTrue(manager.last_error_hint)

    def test_vm_tools_leave_through_pamac(self):
        vm = VideoDriver(name="video-virtualmachine", packages=("open-vm-tools",))
        _manager, commands, root_request, _live, completed = self._run(
            "remove_driver", vm
        )
        self.assertEqual(
            commands, [["/usr/bin/pamac-installer", "--remove", "open-vm-tools"]]
        )
        root_request.assert_not_called()
        self.assertEqual(completed, [True])

    def test_repair_installs_absent_reinstalls_present(self):
        driver = VideoDriver("video-nvidia", branch="current")
        packages = ["nvidia-utils", "linux-big73-nvidia-open"]

        def url(name):
            return f"https://mirror.test/{name}-1-x86_64.pkg.tar.zst"

        # installed, kept nouveau fallback -> Pamac's arguments, gpu configure
        for installed, kept, arguments, configure in (
            (set(packages), None, [url(name) for name in packages], False),
            (set(packages), "display failed", [url(name) for name in packages], True),
            (
                {"nvidia-utils"},
                None,
                ["linux-big73-nvidia-open", url("nvidia-utils")],
                False,
            ),
            ({"mesa"}, None, packages, False),
        ):
            manager = GpuDriverManager()
            manager._thread_launcher = lambda target, args: target(*args)
            plan = {"install": packages, "replace": [], "missing": []}
            with (
                patch.object(gpu_drivers.gpu_cli, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(manager, "_plan", return_value=plan),
                patch.object(
                    gpu_drivers.gpu, "installed_packages", return_value=installed
                ),
                patch.object(
                    gpu_drivers.gpu_fallback, "persisted_reason", return_value=kept
                ),
                patch.object(
                    manager,
                    "_repository_files",
                    side_effect=lambda names, _output: [url(name) for name in names],
                ) as repository_files,
                patch.object(manager, "_pamac_transaction") as transaction,
            ):
                manager.repair_driver(driver)
            with self.subTest(installed=sorted(installed), kept=kept):
                self.assertEqual(transaction.call_args.args[0], arguments)
                # pacman -Sp lists nothing without a target.
                self.assertEqual(
                    repository_files.called, not installed.isdisjoint(packages)
                )
                self.assertEqual(
                    transaction.call_args.kwargs["configure_gpu"], configure
                )

    def test_unread_packages_repair_nothing(self):
        manager = GpuDriverManager()
        plan = {"install": ["nvidia-utils"], "replace": [], "missing": []}
        done = []
        with (
            patch.object(manager, "_plan", return_value=plan),
            patch.object(gpu_drivers.gpu, "installed_packages", return_value=set()),
            patch.object(manager, "_pamac_transaction") as transaction,
        ):
            manager._repair(VideoDriver("video-nvidia"), None, None, done.append)
        transaction.assert_not_called()
        self.assertEqual(done, [False])
        self.assertIn("could not be read", manager.last_error_hint)

    def test_unread_packages_list_no_driver(self):
        with (
            patch.object(gpu_drivers.gpu, "installed_packages", return_value=set()),
            self.assertRaises(CommandError),
        ):
            GpuDriverManager().get_video_drivers()

    def test_repository_files_at_installed_version(self):
        cached = "/var/cache/pacman/pkg/nvidia-utils-620.70.06-2-x86_64.pkg.tar.zst"
        remote = "https://mirror.test/nvidia-utils-620.70.06-2-x86_64.pkg.tar.zst"
        plain = "http://mirror.test/nvidia-utils-620.70.06-2-x86_64.pkg.tar.zst"
        installed = "nvidia-utils 620.70.06-2\n"
        # pacman -Sp line -> files given to Pamac (None: refused)
        for listed, expected in (
            (f"nvidia-utils 620.70.06-2 file://{cached}\n", [cached]),
            (f"nvidia-utils 620.70.06-2 {remote}\n", [remote]),
            (f"nvidia-utils 620.70.06-2 {plain}\n", [plain]),
            ("nvidia-utils 620.80.01-1 https://mirror.test/x.pkg.tar.zst\n", None),
            ("nvidia-utils 620.70.06-2 --root=/tmp/x\n", None),
            ("", None),
        ):
            results = [
                SimpleNamespace(returncode=0, stdout=listed, stderr=""),
                SimpleNamespace(returncode=0, stdout=installed, stderr=""),
            ]
            manager = GpuDriverManager()
            with (
                patch.object(gpu_drivers.subprocess, "run", side_effect=results),
                self.subTest(listed=listed),
            ):
                self.assertEqual(
                    manager._repository_files(["nvidia-utils"], None), expected
                )
        # Without the installed version, no repository file counts as it.
        results = [
            SimpleNamespace(
                returncode=0, stdout=f"nvidia-utils 620.70.06-2 {remote}\n", stderr=""
            ),
            SimpleNamespace(returncode=1, stdout="", stderr="error: database locked"),
        ]
        with patch.object(gpu_drivers.subprocess, "run", side_effect=results):
            self.assertIsNone(
                GpuDriverManager()._repository_files(["nvidia-utils"], None)
            )

    def test_cli_runs_through_pkexec(self):
        manager = GpuDriverManager()
        launched = []
        manager._thread_launcher = lambda target, args: launched.append((target, args))
        with patch("core.privileged.is_root", return_value=False):
            manager.run_cli_command(["gpu", "install"], None, None, None, "Install")
        target, args = launched[0]
        self.assertEqual(target.__name__, "_run_command")
        self.assertEqual(args[0][0], "pkexec")
        self.assertEqual(args[0][2:], ["gpu", "install"])

    def test_failed_root_request_reports_failure(self):
        from core import base_manager

        manager = GpuDriverManager()
        manager._thread_launcher = lambda target, args: target(*args)
        outputs, completed = [], []
        failing = ["sh", "-c", "echo 'error: failed to commit transaction'; exit 1"]
        with patch.object(base_manager, "cli_command", return_value=failing):
            manager.run_cli_command(
                ["gpu", "configure"], None, outputs.append, completed.append, "Setup"
            )
        self.assertEqual(completed, [False])
        self.assertIn("Setup failed (exit code: 1)", outputs)


if __name__ == "__main__":
    unittest.main()
