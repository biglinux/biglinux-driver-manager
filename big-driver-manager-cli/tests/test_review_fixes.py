"""Regressions for the review of the GPU stack (2026-10-19)."""

import argparse
import os
import runpy
import signal
import subprocess
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    gpu_cli,
    gpu_fallback,
    gpu_install,
    gpu_mode,
    gpu_plan,
    gpu_report,
    gpu_setup,
    initramfs,
    kernel_packages,
    mhwd_leftovers,
    nvidia_branches,
    pacman,
    pamac,
    pci,
    privileged,
    running_system,
    safe_video,
    system_files,
    target_root,
    term,
)
from core.gpu_plan import build_plan
from core.nvidia_branches import NvidiaChip, choose_nvidia
from core.pci import PciDevice
from package_fakes import installed_list, repository_list

VGA = 0x030000
INTEL = PciDevice("0000:00:02.0", "8086", "a7a0", VGA, boot_vga=True)
ADA = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
PASCAL = PciDevice("0000:02:00.0", "10de", "1c03", VGA)
KEPLER = PciDevice("0000:03:00.0", "10de", "1004", VGA)
ASPEED = PciDevice("0000:05:00.0", "1a03", "2000", VGA, boot_vga=True)
CHIPS = {
    "28a0": NvidiaChip(
        "28a0", "RTX 4060", None, frozenset({"kernelopen", "runtimepm"})
    ),
    "1c03": NvidiaChip("1c03", "GTX 1060", "580.xx", frozenset()),
    "1004": NvidiaChip("1004", "GTX 780", "470.xx", frozenset()),
}
REPO = {
    "nvidia-utils",
    "nvidia-settings",
    "linux-big-nvidia-open",
    "nvidia-580xx-utils",
    "nvidia-580xx-settings",
    "linux-big-nvidia-580xx",
}
SHARE = Path(__file__).resolve().parent.parent / "usr/share/big-driver-manager-cli"


class TestChoice(unittest.TestCase):
    def test_without_nvidias_table_nothing_is_guessed(self):
        choice = choose_nvidia([PASCAL], {})
        self.assertIsNone(choice.branch)
        self.assertIn("supported-gpus.json missing", choice.unsupported[0])

    def test_chips_no_single_branch_drives_get_none(self):
        choice = choose_nvidia([ADA, KEPLER], CHIPS)
        self.assertIsNone(choice.branch)
        self.assertEqual(len(choice.unsupported), 2)

    def test_mixed_generations_use_the_branch_they_share(self):
        choice = choose_nvidia([ADA, PASCAL], CHIPS)
        self.assertEqual((choice.branch, choice.compatible), ("580xx", ["580xx"]))

    def test_a_bmc_vga_is_not_a_hybrid_machine(self):
        self.assertFalse(pci.is_hybrid([ASPEED, ADA]))
        self.assertFalse(
            build_plan([ASPEED, ADA], ["linux-big"], REPO, chips=CHIPS).hybrid
        )
        self.assertTrue(pci.is_hybrid([INTEL, ADA]))


class TestPlanBookkeeping(unittest.TestCase):
    def test_installed_lib32_is_kept_when_multilib_is_gone(self):
        plan = build_plan(
            [ADA], ["linux-big"], REPO, chips=CHIPS, installed={"lib32-nvidia-utils"}
        )
        self.assertIn("lib32-nvidia-utils", plan.wanted)
        self.assertNotIn("lib32-nvidia-utils", plan.install + plan.unavailable)
        installed = {"nvidia-utils", "lib32-nvidia-utils"}
        self.assertNotIn(
            "lib32-nvidia-utils",
            gpu_plan.packages_to_replace(plan, installed, ["linux-big"])[0],
        )

    def test_replacement_keeps_what_the_plan_wants(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            install=["nvidia-utils"],
            wanted=["nvidia-utils", "lib32-nvidia-utils"],
            kernels=["linux-big"],
        )
        installed = {"nvidia-utils", "lib32-nvidia-utils", "linux-big-nvidia"}
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, installed, ["linux-big"]),
            (["linux-big-nvidia"], set()),
        )

    def test_essential_missing(self):
        plan = build_plan([ADA], ["linux-big", "linux72-comm"], REPO, chips=CHIPS)
        # linux72-comm has no module package: DKMS and its headers are essential
        self.assertEqual(
            sorted(gpu_plan.essential_missing(plan)),
            ["linux72-comm-headers", "nvidia-open-dkms"],
        )
        self.assertEqual(
            gpu_plan.essential_missing(
                build_plan([ADA], ["linux-big"], REPO, chips=CHIPS)
            ),
            [],
        )


class TestOldGpuManagerCommand(unittest.TestCase):
    def test_mode_is_applied_only_when_the_status_was_read(self):
        script = Path(__file__).parents[1] / "usr/bin/biglinux-gpu-manager"
        for status, code, applied in (
            ('echo \'{"mode": "nvidia"}\'', 0, "gpu mode nvidia\n"),
            ("echo '{\"mode\": null}'", 0, "gpu mode hybrid\n"),
            ("exit 1", 1, ""),
        ):
            with self.subTest(status=status), TemporaryDirectory() as tmp:
                cli, log = Path(tmp) / "cli", Path(tmp) / "log"
                log.touch()
                cli.write_text(
                    f'[ "$2" = status ] && {{ {status}; exit; }}\necho "$*" >{log}\n'
                )
                text = script.read_text(encoding="utf-8").replace(
                    "/usr/bin/big-driver-manager-cli", f"/bin/sh {cli}"
                )
                copy = Path(tmp) / "manager"
                copy.write_text(text)
                result = subprocess.run(["bash", str(copy)], check=False)
                self.assertEqual(result.returncode, code)
                self.assertEqual(log.read_text(), applied)


class TestInstallSafety(unittest.TestCase):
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

    def test_applying_integrated_unloads_nvidia_now(self):
        with (
            patch.object(pci, "scan_pci", return_value=[INTEL, ADA]),
            patch.object(term, "run_shown", return_value=True) as run,
            patch.object(gpu_mode, "apply_mode") as apply_mode,
        ):
            apply_mode.return_value = gpu_mode.ModeChange(mode="integrated")
            gpu_setup.apply_mode("integrated", Path("/"), live=True)
        self.assertIn(
            [
                "modprobe",
                "-r",
                "nvidia_drm",
                "nvidia_uvm",
                "nvidia_modeset",
                "nvidia",
            ],
            [c.args[0] for c in run.call_args_list],
        )

    def test_integrated_for_another_root_unloads_nothing(self):
        with (
            patch.object(pci, "scan_pci", return_value=[INTEL, ADA]),
            patch.object(term, "run_shown", return_value=True) as run,
            patch.object(gpu_mode, "apply_mode") as apply_mode,
        ):
            apply_mode.return_value = gpu_mode.ModeChange(mode="integrated")
            gpu_setup.apply_mode("integrated", Path("/mnt"), live=False)
        self.assertNotIn("modprobe", [c.args[0][0] for c in run.call_args_list])


class TestSddmChaining(unittest.TestCase):
    def test_runs_the_display_command_configured_before(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            (tmp / "sddm.conf.d").mkdir()
            previous = tmp / "custom-xsetup"
            previous.write_text(f'#!/bin/sh\necho ran > "{tmp}/ran"\n')
            previous.chmod(0o755)
            (tmp / "sddm.conf").write_text(f"[X11]\nDisplayCommand={previous}\n")
            (tmp / "sddm.conf.d/zz-big-driver-manager-prime.conf").write_text(
                gpu_mode.SDDM_DROPIN_TEXT
            )
            env = dict(os.environ, BDM_SDDM_DIR=str(tmp), BDM_PRIME_SCRIPT="true")
            subprocess.run(
                ["sh", str(SHARE / "prime-xrandr-sddm.sh")], env=env, check=True
            )
            self.assertEqual((tmp / "ran").read_text().strip(), "ran")


class TestEnvironmentAsRoot(unittest.TestCase):
    def test_paths_change_only_in_test_mode(self):
        for testing, expected in (("", "/sys"), ("0", "/sys"), ("1", "/tmp/fake")):
            environment = {"BDM_TEST": testing, "BDM_SYS_ROOT": "/tmp/fake"}
            with (
                self.subTest(testing=testing),
                patch.dict(os.environ, environment),
            ):
                self.assertEqual(
                    running_system.overridable("BDM_SYS_ROOT", "/sys"), Path(expected)
                )


if __name__ == "__main__":
    unittest.main()


def mounts(nosuid: tuple[str, ...] = ()):
    """os.statvfs that reports a nosuid mount for paths under ``nosuid``."""

    def statvfs(path):
        inside = any(str(path).startswith(prefix) for prefix in nosuid)
        flags = os.ST_NOSUID if inside else 0
        return os.statvfs_result((4096, 4096, 1, 1, 1, 1, 1, 1, flags, 255))

    return patch.object(os, "statvfs", side_effect=statvfs)


class TestRootRedirection(unittest.TestCase):
    def _refusal(
        self, modes, owners=None, hooks=False, root="/run/media/user/stick/root"
    ):
        """modes/owners by absolute path; anything else: root, 0755 directory."""
        import stat as st

        owners = owners or {}

        def lstat(path):
            path = str(path)
            mode = modes.get(path, st.S_IFDIR | 0o755)
            return os.stat_result((mode, 0, 0, 0, owners.get(path, 0), 0, 0, 0, 0, 0))

        args = argparse.Namespace(root=Path(root), pmconfig=None, no_load=False)
        with (
            mounts(),
            patch.object(os, "lstat", side_effect=lstat),
            patch.object(os.path, "lexists", return_value=hooks),
        ):
            return target_root.refusal(args)

    def test_a_user_owned_directory_above_the_target_is_refused(self):
        reason = self._refusal({}, owners={"/run/media/user": 1000})
        self.assertIn("/run/media/user is not owned by root", reason)

    def test_a_world_writable_sticky_directory_above_is_fine(self):
        import stat as st

        self.assertIsNone(
            self._refusal({"/run/media": st.S_IFDIR | st.S_ISVTX | 0o777})
        )

    def test_a_world_writable_directory_above_without_sticky_bit_is_refused(self):
        import stat as st

        reason = self._refusal({"/run/media": st.S_IFDIR | 0o777})
        self.assertIn("/run/media is writable", reason)

    def test_pacman_hook_directories_of_the_target_are_checked(self):
        import stat as st

        reason = self._refusal(
            {"/run/media/user/stick/root/etc/pacman.d/hooks": st.S_IFDIR | 0o777},
            hooks=True,
        )
        self.assertIn("pacman.d/hooks", reason)

    def test_user_owned_target_refused(self):
        reason = self._refusal({}, owners={"/run/media/user/stick/root": 1000})
        self.assertIn("root is not owned by root", reason)

    def test_writable_config_directory_refused(self):
        import stat as st

        # Sticky passes the ancestor check, yet any user could plant the
        # repository the configuration names.
        for directory in (st.S_IFDIR | 0o777, st.S_IFDIR | st.S_ISVTX | 0o777):
            modes = {
                "/opt/mhwd": directory,
                "/opt/mhwd/pacman-mhwd.conf": st.S_IFREG | 0o644,
            }

            def lstat(path, modes=modes):
                mode = modes.get(str(path), st.S_IFDIR | 0o755)
                return os.stat_result((mode, 0, 0, 0, 0, 0, 0, 0, 0, 0))

            args = argparse.Namespace(
                root=None, pmconfig=Path("/opt/mhwd/pacman-mhwd.conf"), no_load=False
            )
            with (
                self.subTest(mode=oct(directory)),
                mounts(),
                patch.object(os, "lstat", side_effect=lstat),
            ):
                reason = target_root.refusal(args)
                self.assertIn("/opt/mhwd is writable", reason)

    def test_self_cancelling_dotdot_refused(self):
        reason = self._refusal({}, root="/run/media/user/stick/../stick/root")
        self.assertIn("contains ..", reason)

    def test_symlink_or_dotdot_refused(self):
        with TemporaryDirectory() as t:
            link = Path(t) / "x"
            link.symlink_to("/usr")
            for args in (
                argparse.Namespace(root=link, pmconfig=None, no_load=False),
                argparse.Namespace(root=link / "..", pmconfig=None, no_load=False),
                argparse.Namespace(
                    root=None, pmconfig=link / "../etc/pacman.conf", no_load=False
                ),
            ):
                with self.subTest(args=args):
                    reason = target_root.refusal(args)
                    self.assertRegex(reason, "resolves to|contains [.][.]|only /opt")

    def test_removable_media_target_refused(self):
        stick = "/run/media/user/stick"
        with mounts(nosuid=(stick,)):
            args = argparse.Namespace(
                root=Path(f"{stick}/root"), pmconfig=None, no_load=False
            )
            self.assertIn("nosuid mount", target_root.refusal(args))

    def test_only_offline_repository_config_accepted(self):
        for path in (
            # Root-owned, mode 0444, in a 0555 directory: the caller's argv,
            # on a /proc mounted without nosuid in the installer's target.
            "/tmp/calamares-root/proc/4242/cmdline",
            "/etc/pacman.conf",
            "/run/media/user/stick/pacman.conf",
        ):
            with self.subTest(path=path), mounts():
                args = argparse.Namespace(root=None, pmconfig=Path(path), no_load=False)
                reason = target_root.refusal(args)
                self.assertIn("only /opt/mhwd/pacman-mhwd.conf", reason)


class TestPrivilegedEntry(unittest.TestCase):
    """What gpu_cli.run refuses before an action runs, whoever calls it."""

    ACTIONS = (
        (gpu_install, "install_with_pacman"),
        (gpu_install, "plan_from_options"),
        (gpu_install, "remove"),
        (gpu_setup, "apply_mode"),
    )

    def _run(self, root_user: bool, **fields):
        args = argparse.Namespace(
            json=False, argv=None, root=None, pmconfig=None, no_load=False
        )
        vars(args).update(fields)
        called = []

        def action(name):
            return lambda *_args: called.append(name) or 0

        with ExitStack() as patches:
            for owner, name in self.ACTIONS:
                patches.enter_context(patch.object(owner, name, action(name)))
            patches.enter_context(
                patch.dict(gpu_cli.ROOT_ONLY, {n: action(n) for n in gpu_cli.ROOT_ONLY})
            )
            patches.enter_context(
                patch.object(privileged, "is_root", return_value=root_user)
            )
            elevate = patches.enter_context(
                patch.object(privileged, "elevate", return_value=77)
            )
            code = gpu_cli.run(args)
        return code, called, elevate.called

    def test_user_tree_refused_before_action(self):
        with TemporaryDirectory() as user_tree:  # owned by the user running the tests
            for action, extra in (
                ("install", {}),
                ("plan", {}),
                ("mode", {"mode": "hybrid"}),
            ):
                for target in (
                    {"root": Path(user_tree)},
                    {"pmconfig": Path(user_tree) / "pacman.conf"},
                ):
                    with self.subTest(action=action, target=target):
                        code, called, elevated = self._run(
                            True, gpu_action=action, **extra, **target
                        )
                        self.assertEqual(code, term.EXIT_USAGE)
                        self.assertEqual(called, [])
                        self.assertFalse(elevated)

    def test_unit_actions_need_root(self):
        """Guards: security refusal: they never ask for a password either."""
        for action in ("boot", "display-check", "display-failed", "enable-modeset"):
            with self.subTest(action=action):
                self.assertEqual(self._run(True, gpu_action=action)[1], [action])
                code, called, elevated = self._run(False, gpu_action=action)
                self.assertEqual(code, term.EXIT_NOT_ROOT)
                self.assertEqual(called, [])
                self.assertFalse(elevated)


class TestPamacSteps(unittest.TestCase):
    def test_hook_configure_loads_no_module(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            load=[["modprobe", "nvidia_drm"]],
        )
        commands = []
        with (
            patch.object(system_files.os, "geteuid", return_value=0),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(pci, "scan_pci", return_value=[INTEL, ADA]),
            patch.object(gpu_plan, "build_plan", return_value=plan),
            patch.object(system_files, "write_files", return_value=[]),
            patch.object(gpu_fallback, "let_nvidia_try_again", return_value=True),
            patch.object(gpu_setup, "_integrated_mode", return_value=False),
            patch.object(gpu_setup, "_enable_services"),
            patch.object(gpu_fallback, "verify_nvidia") as verify,
            patch.object(
                term, "run_shown", side_effect=lambda c: commands.append(c) or True
            ),
        ):
            self.assertEqual(gpu_setup.configure(load=False), 0)
        self.assertNotIn(["modprobe", "nvidia_drm"], commands)
        verify.assert_not_called()

    def test_live_removal_stays_on_pacman(self):
        with TemporaryDirectory() as t:
            marker = Path(t) / "livefs-pkgs.txt"
            marker.touch()
            with (
                patch.object(running_system, "LIVE_MARKER", marker),
                patch.object(privileged, "is_root", return_value=True),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(term, "run_shown", return_value=True) as run,
                patch.object(pamac, "run") as pamac_run,
                patch.object(gpu_setup, "configure", return_value=0),
            ):
                self.assertEqual(gpu_install.remove(), 0)
        pamac_run.assert_not_called()
        self.assertEqual(run.call_args.args[0][:3], ["pacman", "-Rn", "--noconfirm"])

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

    def test_configure_without_branch_loads_no_nvidia(self):
        broadcom = PciDevice("0000:04:00.0", "14e4", "4311", 0x028000)
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(pci, "scan_pci", return_value=[INTEL, ADA, broadcom]),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(pacman, "repositories", return_value=repository_list(REPO)),
            patch.object(nvidia_branches, "load_supported_gpus", return_value=CHIPS),
            patch.object(running_system, "detect_virtualization", return_value=None),
            patch.object(gpu_setup, "clean_up_nvidia"),
            patch.object(gpu_setup, "_enable_services"),
            patch.object(gpu_setup, "_load_modules") as load,
        ):
            self.assertEqual(gpu_setup.configure(load=True), 0)
        commands = load.call_args.args[0]
        self.assertIn(["modprobe", "wl"], commands)
        self.assertNotIn(["modprobe", "nvidia_drm"], commands)

    def test_configure_with_driver_reports_failed_rebuild(self):
        # The old initramfs still blacklists nouveau's replacement.
        plan = gpu_plan.GpuPlan(nvidia=nvidia_branches.NvidiaChoice(branch="current"))
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(pci, "scan_pci", return_value=[INTEL, ADA]),
            patch.object(gpu_plan, "build_plan", return_value=plan),
            patch.object(system_files, "write_files", return_value=[]),
            patch.object(gpu_fallback, "let_nvidia_try_again", return_value=False),
            patch.object(gpu_setup, "_enable_services"),
        ):
            self.assertEqual(gpu_setup.configure(load=False), term.EXIT_FAILED)

    def test_configure_reports_failed_rebuild(self):
        # The old initramfs still blacklists or loads what was cleared.
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(pci, "scan_pci", return_value=[INTEL]),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(pacman, "repositories", return_value=repository_list(REPO)),
            patch.object(nvidia_branches, "load_supported_gpus", return_value=CHIPS),
            patch.object(running_system, "detect_virtualization", return_value=None),
            patch.object(gpu_setup, "clean_up_nvidia", return_value=False),
            patch.object(gpu_setup, "_enable_services"),
        ):
            self.assertEqual(gpu_setup.configure(load=False), term.EXIT_FAILED)

    def test_configure_without_the_card_changes_nothing(self):
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(pci, "scan_pci", return_value=[INTEL]),
            patch.object(gpu_setup, "set_up") as set_up,
            patch.object(gpu_setup, "clean_up_nvidia") as clean_up,
        ):
            self.assertEqual(gpu_setup.configure(load=False), 0)
        set_up.assert_not_called()
        clean_up.assert_not_called()

    def test_hook_leaves_our_own_switch_alone(self):
        # The pacman transactions of a switch carry the variable to the hook.
        with (
            patch.object(term, "show"),
            patch.object(term.subprocess, "run") as transaction,
        ):
            gpu_install._run_pacman(["pacman", "-Rn", "nvidia-utils"])
        environment = transaction.call_args.kwargs["env"]
        self.assertEqual(environment[gpu_install.SETUP_FOLLOWS], "1")
        args = argparse.Namespace(
            gpu_action="configure", no_load=True, root=None, pmconfig=None
        )
        with (
            patch.dict(os.environ, {gpu_install.SETUP_FOLLOWS: "1"}),
            patch.object(privileged, "is_root", return_value=True),
            patch.object(gpu_setup, "configure") as configure,
        ):
            self.assertEqual(gpu_cli.run(args), 0)
        configure.assert_not_called()

    def test_hook_in_chroot_changes_nothing(self):
        # An image build scans the build host's cards, not the target's; a
        # chroot opened from live media (the installer) runs on the target.
        args = argparse.Namespace(
            gpu_action="configure", no_load=True, root=None, pmconfig=None
        )
        cases = (
            # chroot, host is live media, configured
            (True, False, False),
            (False, False, True),
            (True, True, True),
        )
        for chroot, live_host, configured in cases:
            with (
                self.subTest(chroot=chroot, live_host=live_host),
                TemporaryDirectory() as t,
                patch.dict(os.environ, clear=False) as env,
                patch.object(privileged, "is_root", return_value=True),
                patch.object(running_system, "in_chroot", return_value=chroot),
                patch.object(running_system, "HOST_LIVE_MARKER", Path(t) / "livefs"),
                patch.object(gpu_setup, "configure", return_value=0) as configure,
            ):
                env.pop(gpu_install.SETUP_FOLLOWS, None)
                if live_host:
                    running_system.HOST_LIVE_MARKER.touch()
                self.assertEqual(gpu_cli.run(args), 0)
            self.assertEqual(configure.called, configured)

    def test_chroot_read_from_systemd_detect_virt(self):
        for code, expected in ((0, True), (1, False)):
            done = subprocess.CompletedProcess([], code)
            with (
                self.subTest(code=code),
                patch.object(
                    running_system.subprocess, "run", return_value=done
                ) as run,
            ):
                self.assertEqual(running_system.in_chroot(), expected)
            self.assertEqual(run.call_args.args[0], ["systemd-detect-virt", "--chroot"])

    def test_ctrl_c_lets_pamac_answer(self):
        # Ctrl+C reaches the whole foreground group; Pamac takes its time to
        # cancel, and the command line waits for its exit code.
        with TemporaryDirectory() as t:
            stub = Path(t) / "fake-pamac"
            stub.write_text(
                "#!/bin/bash\n"
                "trap 'kill $!; sleep 1; echo cancelled; exit 3' INT\n"
                "echo ready\n"
                "sleep 30 & wait\n"
            )
            stub.chmod(0o755)
            core = Path(gpu_cli.__file__).resolve().parent.parent
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]);"
                "from core import pamac; pamac.PAMAC = sys.argv[2];"
                "pamac.refuse_root = lambda: None;"
                "sys.exit(pamac.run([]))"
            )
            child = subprocess.Popen(
                [sys.executable, "-c", code, str(core), str(stub)],
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            for line in child.stdout:
                if "ready" in line:
                    break
            else:
                child.wait(timeout=20)
                self.fail("fake Pamac never started")
            os.killpg(child.pid, signal.SIGINT)
            out, _ = child.communicate(timeout=20)
        self.assertIn("cancelled", out)
        self.assertEqual(child.returncode, 3)

    def test_loads_only_modules_the_kernel_has(self):
        # The plan recommends drivers; a module the running kernel lacks
        # (package or DKMS build) is not loaded, and without wl the open
        # Broadcom drivers stay loaded.
        load = [
            ["modprobe", "-r", "b43"],
            ["modprobe", "-r", "bcma"],
            ["modprobe", "wl"],
            ["modprobe", "nvidia_drm"],
        ]
        for present, expected in (
            ({"wl", "nvidia_drm"}, load),
            ({"nvidia_drm"}, [["modprobe", "nvidia_drm"]]),
            ({"wl"}, load[:3]),
            (set(), []),
        ):
            commands = []
            with (
                patch.object(
                    gpu_setup, "_module_exists", side_effect=present.__contains__
                ),
                patch.object(
                    term,
                    "run_shown",
                    side_effect=lambda c, out=commands: out.append(c) or True,
                ),
            ):
                gpu_setup._load_modules(load)
            self.assertEqual(commands, expected, present)

    def test_both_configure_paths_filter_the_loads(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            load=[
                ["modprobe", "-r", "b43"],
                ["modprobe", "wl"],
                ["modprobe", "nvidia_drm"],
            ],
        )
        # Both paths: with the NVIDIA driver installed and without it.
        for installed, present in (
            ({"nvidia-utils"}, {"nvidia_drm"}),
            ({"mesa"}, {"nvidia_drm"}),
            ({"nvidia-utils"}, {"nvidia_drm", "wl"}),
            ({"mesa"}, {"wl"}),
        ):
            commands = []
            with (
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list(installed),
                ),
                patch.object(pci, "scan_pci", return_value=[ADA]),
                patch.object(gpu_plan, "build_plan", return_value=plan),
                patch.object(system_files, "write_files", return_value=[]),
                patch.object(gpu_fallback, "let_nvidia_try_again"),
                patch.object(gpu_setup, "_integrated_mode", return_value=False),
                patch.object(gpu_fallback, "verify_nvidia"),
                patch.object(gpu_setup, "clean_up_nvidia"),
                patch.object(gpu_setup, "_enable_services"),
                patch.object(
                    gpu_setup, "_module_exists", side_effect=present.__contains__
                ),
                patch.object(
                    term,
                    "run_shown",
                    side_effect=lambda c, out=commands: out.append(c) or True,
                ),
            ):
                self.assertEqual(gpu_setup.configure(), 0)
            loaded = "wl" in present
            self.assertEqual(["modprobe", "-r", "b43"] in commands, loaded, present)
            self.assertEqual(
                ["modprobe", "wl"] in commands, loaded, (installed, present)
            )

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

    def test_removal_keeps_owed_rebuild_until_done(self):
        script = SHARE.parent / "libalpm/scripts/big-driver-manager-cleanup"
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
                    runpy.run_path(str(script))
                case = (owed_before, live, status)
                self.assertEqual(exit_.exception.code, 0, case)
                commands = [call.args[0] for call in run.call_args_list]
                self.assertEqual(commands, [["mkinitcpio", "-P"]] * rebuilds, case)
                self.assertEqual(owed.exists(), owed_after, case)


class TestAtomicWriteLeftovers(unittest.TestCase):
    def test_dead_writers_staging_is_removed(self):
        with TemporaryDirectory() as t:
            target = Path(t) / "x.conf"
            dead = Path(t) / ".x.conf.999999999"
            alive = Path(t) / f".x.conf.{os.getppid()}"
            other = Path(t) / ".y.conf.999999999"
            for path in (dead, alive, other):
                path.write_text("partial")
            system_files.write_atomically(target, "new\n")
            self.assertEqual(target.read_text(), "new\n")
            self.assertFalse(dead.exists())
            self.assertTrue(alive.exists())
            self.assertTrue(other.exists())

    def test_forgetting_software_keeps_the_nouveau_fallback(self):
        from core import gpu_fallback

        with TemporaryDirectory() as t:
            root = Path(t)
            for relative in (
                *safe_video.REMEMBERED,
                gpu_fallback.PERSIST_REASON,
            ):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text("x\n")
            removed = safe_video.forget(root)
            self.assertEqual(removed, list(safe_video.REMEMBERED))
            self.assertTrue((root / gpu_fallback.PERSIST_REASON).exists())


class TestStatusFallback(unittest.TestCase):
    def test_fallback_shown_only_without_the_nvidia_driver(self):
        info = {
            "mode": "hybrid",
            "nvidia_fallback": None,
            "nvidia_fallback_persisted": "no login screen appeared",
            "hybrid": True,
            "nvidia": True,
            "nvidia_driver": "580xx",
        }
        for in_use, shown in ((True, False), (False, True)):
            with patch.object(term, "show_note") as note:
                gpu_report.show_status({**info, "nvidia_in_use": in_use})
            warned = any(
                "no login screen appeared" in str(c) for c in note.call_args_list
            )
            self.assertEqual(warned, shown, in_use)
