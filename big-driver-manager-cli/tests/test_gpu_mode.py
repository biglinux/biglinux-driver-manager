"""core.gpu_mode, core.gpu_cli and the PRIME xrandr scripts."""

import argparse
import os
import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import ClassVar
from unittest.mock import patch

from core import (
    gpu_cli,
    gpu_mode,
    gpu_plan,
    initramfs,
    kernel_packages,
    mhwd_leftovers,
    nvidia_branches,
    pamac,
    pci,
    running_system,
    system_files,
    target_root,
    term,
)
from core.pci import PciDevice
from core.subprocess_env import CommandError
from package_fakes import installed_list, repository_list

VGA = 0x030000
INTEL = PciDevice("0000:00:02.0", "8086", "a7a0", VGA, boot_vga=True)
NVIDIA = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
HYBRID = [INTEL, NVIDIA]
SHARE = Path(__file__).resolve().parent.parent / "usr/share/big-driver-manager-cli"


def _with_display_managers(root: Path, *names: str) -> None:
    markers = {"lightdm": "etc/lightdm", "sddm": "usr/bin/sddm", "gdm": "usr/share/gdm"}
    for name in names:
        path = root / markers[name]
        if name == "sddm":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        else:
            path.mkdir(parents=True, exist_ok=True)


class TestModes(unittest.TestCase):
    def test_nvidia_mode_writes_xorg_and_greeter_hooks_for_installed_dms(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            _with_display_managers(root, "lightdm")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertIn(gpu_mode.NVIDIA_PRIMARY_XORG, change.written)
            self.assertIn(gpu_mode.LIGHTDM_DROPIN, change.written)
            self.assertNotIn(gpu_mode.SDDM_DROPIN, change.written)  # no SDDM here
            self.assertIn(gpu_mode.SESSION_AUTOSTART, change.written)
            self.assertIn("0x00", (root / gpu_mode.MODE_MODPROBE).read_text())
            self.assertTrue(change.needs_initramfs)
            self.assertEqual(gpu_mode.read_mode(root), "nvidia")

    def test_display_manager_found_through_a_link_in_the_target(self):
        """Guards: regression: an absolute link on the way to the marker was
        followed into the running system."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "target-usr/bin").mkdir(parents=True)
            (root / "target-usr/bin/sddm").write_text("")
            (root / "usr").symlink_to("/target-usr")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertIn(gpu_mode.SDDM_DROPIN, change.written)

    def test_links_resolve_inside_the_target_to_the_end(self):
        """Guards: regression: a marker, the mode file or LightDM's folder as
        an absolute link were read through the running system."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "usr/bin").mkdir(parents=True)
            # Exists in the running system, not in the target: no SDDM there.
            (root / "usr/bin/sddm").symlink_to("/proc")
            (root / "srv/lightdm").mkdir(parents=True)
            (root / "srv/lightdm/lightdm.conf").write_text(
                "[Seat:*]\ndisplay-setup-script=/usr/bin/x\n"
            )
            (root / "etc").mkdir()
            (root / "etc/lightdm").symlink_to("/srv/lightdm")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertNotIn(gpu_mode.SDDM_DROPIN, change.written)
            self.assertIn(gpu_mode.LIGHTDM_DROPIN, change.written)
            self.assertTrue(any("lightdm.conf sets" in n for n in change.notes))

            (root / "srv/mode").write_text("hybrid\n")
            (root / gpu_mode.MODE_FILE).unlink()
            (root / gpu_mode.MODE_FILE).symlink_to("/srv/mode")
            self.assertEqual(gpu_mode.read_mode(root), "hybrid")

    def test_marker_in_a_link_loop_is_absent(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "usr/bin").mkdir(parents=True)
            (root / "usr/bin/sddm").symlink_to("/usr/bin/sddm")
            change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertNotIn(gpu_mode.SDDM_DROPIN, change.written)
            self.assertEqual(gpu_mode.read_mode(root), "nvidia")

    def test_linked_mode_file_is_removed(self):
        """Guards: regression: a managed link whose target exists only inside
        the root was left, keeping the NVIDIA blacklist of integrated mode."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "target-only.conf").write_text("blacklist nvidia\n")
            (root / gpu_mode.MODE_MODPROBE).parent.mkdir(parents=True)
            (root / gpu_mode.MODE_MODPROBE).symlink_to("/target-only.conf")
            change = gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertIn(gpu_mode.MODE_MODPROBE, change.removed)
            self.assertFalse((root / gpu_mode.MODE_MODPROBE).is_symlink())
            self.assertTrue(change.needs_initramfs)

    def test_mode_read_where_it_was_written(self):
        """Guards: regression: under a linked folder of another root the mode
        was read from the running system."""
        with TemporaryDirectory() as t:
            root = Path(t)
            (root / "target-etc").mkdir()
            (root / "etc").symlink_to("/target-etc")
            gpu_mode.apply_mode("integrated", HYBRID, root)
            self.assertEqual(gpu_mode.read_mode(root), "integrated")

    def test_lightdm_conf_overriding_the_mode_is_reported(self):
        # LightDM reads lightdm.conf after lightdm.conf.d: its script wins.
        for conf, reported in (
            ("[Seat:*]\ndisplay-setup-script=/usr/bin/x\n", True),
            ("[Seat:*]\n#display-setup-script=/usr/bin/x\n", False),
            ("[LightDM]\ndisplay-setup-script=/usr/bin/x\n", False),
        ):
            with TemporaryDirectory() as t:
                root = Path(t)
                _with_display_managers(root, "lightdm")
                (root / "etc/lightdm/lightdm.conf").write_text(conf)
                change = gpu_mode.apply_mode("nvidia", HYBRID, root)
            self.assertEqual(
                any("lightdm.conf sets" in n for n in change.notes), reported, conf
            )

    def test_back_to_hybrid_removes_every_override(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            _with_display_managers(root, "lightdm", "sddm", "gdm")
            gpu_mode.apply_mode("nvidia", HYBRID, root)
            change = gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertEqual(change.written, [])
            for relative in (
                gpu_mode.MODE_MODPROBE,
                gpu_mode.NVIDIA_PRIMARY_XORG,
                gpu_mode.LIGHTDM_DROPIN,
                gpu_mode.SDDM_DROPIN,
                gpu_mode.SESSION_AUTOSTART,
                gpu_mode.GDM_GREETER_AUTOSTART,
            ):
                self.assertFalse((root / relative).exists(), relative)
            self.assertEqual(gpu_mode.read_mode(root), "hybrid")
            self.assertIn("switcheroo-control.service", change.services)

    def test_integrated_blacklists_and_blocks_every_nvidia_module(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            change = gpu_mode.apply_mode("integrated", HYBRID, root)
            text = (root / gpu_mode.MODE_MODPROBE).read_text()
            for module in ("nvidia", "nvidia_drm", "nvidia_modeset", "nvidia_uvm"):
                self.assertIn(f"install {module} /bin/false", text)
            self.assertEqual(change.services, [])

    def test_same_mode_twice_changes_nothing(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            gpu_mode.apply_mode("integrated", HYBRID, root)
            change = gpu_mode.apply_mode("integrated", HYBRID, root)
            self.assertEqual((change.written, change.removed), ([], []))
            self.assertFalse(change.needs_initramfs)

    def test_modes_need_a_hybrid_machine(self):
        with TemporaryDirectory() as t, self.assertRaises(gpu_mode.GpuModeError):
            gpu_mode.apply_mode("nvidia", [NVIDIA], Path(t))
        with TemporaryDirectory() as t, self.assertRaises(gpu_mode.GpuModeError):
            gpu_mode.apply_mode("turbo", HYBRID, Path(t))

    def test_reads_and_replaces_biglinux_gpu_manager_mode(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            legacy = root / gpu_mode.LEGACY_MODE_FILE
            legacy.parent.mkdir(parents=True)
            for value, expected in (
                ("1", "hybrid"),
                ("11", "nvidia"),
                ("integrated", "integrated"),
            ):
                legacy.write_text(value + "\n")
                self.assertEqual(gpu_mode.read_mode(root), expected)
            gpu_mode.apply_mode("hybrid", HYBRID, root)
            self.assertFalse(legacy.exists())


class TestCli(unittest.TestCase):
    def test_requested_mode_from_cmdline(self):
        cases = {
            ("bdm.gpu=integrated",): "integrated",
            ("bignvidia=3",): "hybrid",
            ("bignvidia=11",): "nvidia",
            ("bignvidia=nvidia",): "nvidia",
            ("bignvidia=99",): None,
            ("quiet",): None,
        }
        for args, expected in cases.items():
            with self.subTest(args=args):
                self.assertEqual(gpu_cli.requested_mode(list(args)), expected)

    def test_redirection_into_a_user_tree_is_refused(self):
        with TemporaryDirectory() as t:  # owned by the user running the tests
            for args in (
                argparse.Namespace(root=Path(t), pmconfig=None, no_load=False),
                argparse.Namespace(
                    root=None, pmconfig=Path(t) / "pacman.conf", no_load=False
                ),
                argparse.Namespace(
                    root=Path(t) / "missing", pmconfig=None, no_load=False
                ),
            ):
                with self.subTest(args=args):
                    self.assertIsNotNone(target_root.refusal(args))

    def test_redirection_to_root_owned_paths_is_accepted(self):
        def lstat(path):
            return os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 0, 0, 0, 0, 0, 0, 0))

        def statvfs(path):
            return os.statvfs_result((4096, 4096, 1, 1, 1, 1, 1, 1, 0, 255))

        args = argparse.Namespace(
            root=Path("/mnt"),
            pmconfig=Path("/opt/mhwd/pacman-mhwd.conf"),
            no_load=False,
        )
        with (
            patch.object(gpu_cli.os, "lstat", side_effect=lstat),
            patch.object(gpu_cli.os, "statvfs", side_effect=statvfs),
        ):
            self.assertIsNone(target_root.refusal(args))

    def test_linked_or_foreign_parents_are_refused(self):
        """Guards: security refusal: each path passes every other check."""
        config = target_root.OFFLINE_PACMAN_CONFIG
        # options, path, its mode and owner
        for options, path, mode, owner in (
            ({"root": Path("/mnt")}, "/mnt/etc", stat.S_IFLNK | 0o755, 0),
            ({"pmconfig": config}, "/opt", stat.S_IFDIR | 0o755, 1000),
            ({"pmconfig": config}, "/opt", stat.S_IFDIR | 0o775, 0),
        ):

            def lstat(name, changed=path, mode=mode, owner=owner):
                if str(name) != changed:
                    mode, owner = stat.S_IFDIR | 0o755, 0
                return os.stat_result((mode, 0, 0, 0, owner, 0, 0, 0, 0, 0))

            args = argparse.Namespace(**{"root": None, "pmconfig": None, **options})
            with (
                self.subTest(path=path, mode=oct(mode), owner=owner),
                patch.object(gpu_cli.os, "lstat", side_effect=lstat),
                patch.object(target_root, "_unresolved", return_value=None),
                patch.object(target_root, "_untrusted_mount", return_value=None),
            ):
                self.assertIn(path, target_root.refusal(args) or "")

    def test_linked_or_nosuid_configuration_is_refused(self):
        """Guards: security refusal: each path passes every other check."""
        config = target_root.OFFLINE_PACMAN_CONFIG
        directory = os.stat_result((stat.S_IFDIR | 0o755, 0, 0, 0, 0, 0, 0, 0, 0, 0))
        args = argparse.Namespace(root=None, pmconfig=config, no_load=False)
        for real, flags, reason in (
            (str(config), 0, None),
            ("/home/user/pacman.conf", 0, "resolves to"),
            (str(config), os.ST_NOSUID, "nosuid"),
        ):
            mount = os.statvfs_result((4096, 4096, 1, 1, 1, 1, 1, 1, flags, 255))
            with (
                self.subTest(real=real, flags=flags),
                patch.object(gpu_cli.os, "lstat", return_value=directory),
                patch.object(gpu_cli.os, "statvfs", return_value=mount),
                patch.object(gpu_cli.os.path, "realpath", return_value=real),
            ):
                refusal = target_root.refusal(args)
                if reason is None:
                    self.assertIsNone(refusal)
                else:
                    self.assertIn(reason, refusal or "")

    def test_enable_modeset_needs_root(self):
        """Guards: security refusal."""
        args = argparse.Namespace(gpu_action="enable-modeset")
        with (
            patch.object(gpu_cli, "is_root", return_value=False),
            patch.object(term, "show_error"),
            patch.object(gpu_cli, "_enable_modeset") as enable,
        ):
            self.assertEqual(gpu_cli.run(args), term.EXIT_NOT_ROOT)
        enable.assert_not_called()

    def test_group_writable_or_symlinked_paths_are_refused(self):
        modes = {"/mnt/usr": stat.S_IFDIR | 0o775, "/mnt/etc": stat.S_IFLNK | 0o777}

        def lstat(path):
            mode = modes.get(str(path), stat.S_IFDIR | 0o755)
            return os.stat_result((mode, 0, 0, 0, 0, 0, 0, 0, 0, 0))

        args = argparse.Namespace(root=Path("/mnt"), pmconfig=None, no_load=False)
        mount = os.statvfs_result((4096, 4096, 1, 1, 1, 1, 1, 1, 0, 255))
        with (
            patch.object(gpu_cli.os, "lstat", side_effect=lstat),
            patch.object(gpu_cli.os, "statvfs", return_value=mount),
        ):
            reason = target_root.refusal(args)
        self.assertIn("/mnt/etc", reason)

    def test_free_from_cmdline(self):
        args = argparse.Namespace(free=False, from_cmdline=True)
        with patch.object(running_system, "cmdline_args", return_value=["driver=free"]):
            self.assertFalse(gpu_cli._nonfree(args))
        with patch.object(running_system, "cmdline_args", return_value=["quiet"]):
            self.assertTrue(gpu_cli._nonfree(args))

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
                patch.object(gpu_cli.gpu_fallback, "recorded", return_value=reason),
                patch.object(pci, "scan_pci", return_value=devices),
                self.subTest(root=root, reason=reason, cards=len(devices)),
            ):
                self.assertEqual(gpu_cli._nonfree(args), expected)

    def test_check_names_only_what_a_kernel_still_lacks(self):

        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(
                "current", open_module=True, open_capable=True
            ),
            kernels=["linux-big", "linux-xanmod"],
            wanted=[
                "nvidia-utils",
                "linux-big-nvidia-open",
                "linux-xanmod-nvidia-open",
                "nvidia-open-dkms",
                "linux-xanmod-headers",
                "nvidia-prime",
            ],
        )
        installed = {"nvidia-utils", "linux-big-nvidia-open", "nvidia-prime"}
        self.assertEqual(
            gpu_plan.kernel_packages_missing(plan, installed),
            ["linux-xanmod-nvidia-open", "nvidia-open-dkms", "linux-xanmod-headers"],
        )

    def test_check_accepts_either_module_flavor(self):
        """The card takes the open module; the proprietary one of the branch
        serves the kernel as well, prebuilt or built by DKMS."""

        chips = {
            "28a0": nvidia_branches.NvidiaChip(
                "28a0", "n", None, frozenset({"kernelopen"})
            )
        }
        for name in ("current", "580xx"):
            branch = nvidia_branches.BRANCHES[name]
            prebuilt = f"linux-big-{branch.open_module}"
            headers = "linux-big-headers"
            # repositories, installed -> packages named
            for repo, installed, missing in (
                ({prebuilt}, set(), [prebuilt]),
                ({prebuilt}, {f"linux-big-{branch.module}"}, []),
                ({prebuilt}, {f"linux-big-lts-{branch.module}"}, [prebuilt]),
                ({prebuilt}, {branch.dkms, headers}, []),
                (set(), {f"linux-big-{branch.module}"}, []),
                (set(), {branch.dkms, headers}, []),
                (set(), {branch.dkms}, [headers]),
                (set(), set(), [branch.open_dkms, headers]),
            ):
                plan = gpu_plan.build_plan(
                    [NVIDIA],
                    ["linux-big"],
                    repo | {branch.open_dkms, headers},
                    chips=chips,
                    installed=installed,
                    nvidia_branch=name,
                )
                with self.subTest(branch=name, repo=repo, installed=installed):
                    self.assertEqual(
                        gpu_plan.kernel_packages_missing(plan, installed), missing
                    )

    def test_check_wants_the_module_an_older_card_runs(self):
        """The open module, prebuilt or built by DKMS, does not drive Pascal."""

        pascal = PciDevice("0000:01:00.0", "10de", "1c03", VGA)
        chips = {
            "1c03": nvidia_branches.NvidiaChip(
                "1c03", "GTX 1060", "580.xx", frozenset()
            )
        }
        wanted = "linux-big-nvidia-580xx"
        for installed, missing in (
            ({"linux-big-nvidia-580xx-open"}, [wanted]),
            ({"nvidia-580xx-open-dkms", "linux-big-headers"}, [wanted]),
            ({wanted}, []),
        ):
            plan = gpu_plan.build_plan(
                [pascal],
                ["linux-big"],
                {wanted},
                chips=chips,
                installed=installed,
                nvidia_branch="580xx",
            )
            with self.subTest(installed=installed):
                self.assertEqual(
                    gpu_plan.kernel_packages_missing(plan, installed), missing
                )

    def test_check_is_silent_without_the_proprietary_driver(self):
        with (
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(gpu_plan, "build_plan") as build,
        ):
            self.assertEqual(gpu_cli._check(), 0)
        build.assert_not_called()

    def test_check_follows_the_installed_branch(self):
        """The hook warns about the installed driver's modules, not about a
        newer branch the card also takes, and never fails."""

        pascal = PciDevice("0000:01:00.0", "10de", "1c03", VGA)
        kepler = PciDevice("0000:01:00.0", "10de", "1004", VGA)
        broadcom = PciDevice("0000:03:00.0", "14e4", "43b1", 0x028000)
        chips = {
            "28a0": nvidia_branches.NvidiaChip("28a0", "RTX 4060", None, frozenset()),
            "1c03": nvidia_branches.NvidiaChip(
                "1c03", "GTX 1060", "580.xx", frozenset()
            ),
            "1004": nvidia_branches.NvidiaChip(
                "1004", "GTX 780", "470.xx", frozenset()
            ),
        }
        # gpu install brings what the repositories have, and plans for every card.
        installable = {"no module"}
        modules = {"linux-big-nvidia", "linux-big-nvidia-580xx"}
        repo = {"linux-big-broadcom-wl", "nvidia-utils", *modules}
        current, legacy = {"nvidia-utils"}, {"nvidia-580xx-utils"}
        # Installed, cards -> the package named, or None when nothing is said
        for name, installed, devices, said in (
            ("kept 580xx", legacy | {"linux-big-nvidia-580xx"}, [NVIDIA], None),
            ("no module", legacy, [NVIDIA], "linux-big-nvidia-580xx"),
            ("no wl", current | modules, [NVIDIA, broadcom], None),
            ("no card", current, [INTEL, broadcom], None),
            ("another card", current, [pascal], "GPU"),
            ("pair", current, [NVIDIA, pascal], "linux-big-nvidia"),
            ("no module anywhere", {"nvidia-470xx-utils"}, [kepler], "470xx-dkms"),
            ("pair with modules", current | modules, [NVIDIA, pascal], None),
        ):
            with (
                self.subTest(name),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list(installed),
                ),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    kernel_packages, "installed_kernels", return_value=["linux-big"]
                ),
                patch.object(
                    gpu_cli.pacman, "repositories", return_value=repository_list(repo)
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=chips
                ),
                patch.object(term, "show") as printed,
            ):
                self.assertEqual(gpu_cli._check(), 0)
                text = "\n".join(c.args[0] for c in printed.call_args_list)
                if said is None:
                    self.assertEqual(text, "")
                else:
                    self.assertIn(said, text)
                self.assertEqual("gpu install" in text, name in installable)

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
                patch.object(gpu_cli, "_build_plan", return_value=plan),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(gpu_cli.subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(gpu_cli._install(args), 0)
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
                patch.object(gpu_cli, "_build_plan", return_value=plan),
                patch.object(target_root, "refusal", return_value=None),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(system_files, "write_files", return_value=[]),
                patch.object(gpu_cli.subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(gpu_cli._install(args), 0)
            commands = [c.args[0] for c in run.call_args_list]
            with self.subTest(root=root):
                self.assertEqual(["modprobe", "nvidia_drm"] in commands, expected)

    def test_a_driver_that_does_not_load_now_is_not_a_failure(self):

        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"], load=[["modprobe", "nvidia_drm"]]
        )
        args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
        with (
            patch.object(gpu_cli, "_build_plan", return_value=plan),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(system_files, "write_files", return_value=[]),
            patch.object(running_system, "in_chroot", return_value=True),
            patch.object(gpu_cli.subprocess, "run") as run,
        ):
            run.side_effect = [type("R", (), {"returncode": c})() for c in (0, 0, 1)]
            self.assertEqual(gpu_cli._install(args), 0)

    def test_failed_pacman_stops_before_files(self):

        plan = gpu_plan.GpuPlan(
            install=["x"], files={gpu_plan.NVIDIA_MODULES_LOAD: "x"}
        )
        with TemporaryDirectory() as t:
            args = argparse.Namespace(root=Path(t), pmconfig=None, no_load=False)
            with (
                patch.object(gpu_cli, "_build_plan", return_value=plan),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(gpu_cli.subprocess, "run") as run,
            ):
                run.return_value.returncode = 1
                self.assertEqual(gpu_cli._install(args), term.EXIT_FAILED)
            self.assertFalse((Path(t) / gpu_plan.NVIDIA_MODULES_LOAD).exists())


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

    def test_other_module_flavour_of_the_same_branch_is_replaced(self):
        plan = self._plan(
            "current",
            ["nvidia-utils", "linux-big-nvidia-open", "linux-xanmod-nvidia-open"],
        )
        installed = {"nvidia-utils", "linux-big-nvidia", "linux-xanmod-nvidia"}
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, installed, self.KERNELS),
            (["linux-big-nvidia", "linux-xanmod-nvidia"], set()),
        )

    def test_nothing_replaced_when_already_right_or_on_free_drivers(self):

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

    def _nouveau_plan(self, install=()):
        """A 470xx-only GPU on a desktop without an X11 session."""

        choice = nvidia_branches.NvidiaChoice(
            branch=None, compatible=["470xx"], declined="470xx"
        )
        return gpu_plan.GpuPlan(
            nvidia=choice, kernels=self.KERNELS, install=list(install)
        )

    # Who needs what, for pacman's dry run: the branch's OpenCL packages and
    # nvidia-prime; CUDA, no part of the branch, only where a test adds it.
    REQUIRED_BY: ClassVar[dict[str, set[str]]] = {
        "nvidia-470xx-utils": {"opencl-nvidia-470xx", "nvidia-prime"},
        "opencl-nvidia-470xx": {"lib32-opencl-nvidia-470xx"},
    }
    DEPENDENTS_470XX = ("opencl-nvidia-470xx", "lib32-opencl-nvidia-470xx")

    def _removal_breaks(self, extra=None):
        """pacman -Rp: what removing ``packages`` leaves without a dependency."""
        required_by = {**self.REQUIRED_BY, **(extra or {})}

        def removal_breaks(packages, root=None):
            needing = set().union(*(required_by.get(p, set()) for p in packages))
            return needing - set(packages)

        return patch.object(
            gpu_cli.pacman, "removal_breaks", side_effect=removal_breaks
        )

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

    def test_live_nouveau_plan_takes_the_card_with_modesetting(self):
        """A live boot with nouveau.modeset=0 (the proprietary entry) left
        nouveau loaded without a card: the plan that keeps it must bind it,
        with modesetting, before the display manager starts."""
        from core import gpu_fallback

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
                patch.object(gpu_cli, "_build_plan", return_value=self._nouveau_plan()),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(pci, "scan_pci", side_effect=[unbound, after, after]),
                patch.object(
                    running_system, "cmdline_args", return_value=["nouveau.modeset=0"]
                ),
                patch.object(gpu_cli, "_integrated_mode", return_value=False),
                patch.object(gpu_fallback, "clear_persisted", return_value=[]),
                patch.object(gpu_fallback, "record"),
                patch.object(gpu_cli, "_settle"),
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
                code = gpu_cli._install(args)
            with self.subTest(bound=after is bound):
                self.assertEqual(code, expected)
                self.assertEqual(commands[-1], ["modprobe", "nouveau", "modeset=1"])

    def test_no_load_changes_packages_and_files_only(self):
        """Inside a chroot of another system (biglinux-grub-restore), / is
        that system, while modprobe would reach the rescue system's kernel."""
        from core import gpu_fallback

        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "livefs-pkgs.txt"),
            patch.object(gpu_cli, "is_root", return_value=True),
            patch.object(gpu_cli, "_install_with_pamac") as pamac_run,
            patch.object(gpu_cli, "_install", return_value=0) as pacman,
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
        pacman.assert_called_once_with(args)

        commands = []
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "livefs-pkgs.txt"),
            patch.object(gpu_cli, "_build_plan", return_value=self._nouveau_plan()),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(self.INSTALLED_470XX),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(gpu_cli, "_clean_up_nvidia", return_value=True) as clean_up,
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
            code = gpu_cli._install(args)
        self.assertEqual(code, 0)
        self.assertEqual([c[:2] for c in commands], [["pacman", "-Rn"]])
        clean_up.assert_called_once()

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
                        gpu_cli.pacman, "repositories", return_value=repository_list()
                    ),
                    patch.object(
                        running_system, "detect_virtualization", return_value=None
                    ),
                    patch.object(
                        nvidia_branches, "load_supported_gpus", return_value=chips
                    ),
                ):
                    plan = gpu_cli._build_plan(args, set(), ["linux-big"])
            with self.subTest(x11=x11):
                self.assertEqual(plan.nvidia.branch, expected)

    def _install(self, plan, installed, results, root=None):
        args = argparse.Namespace(
            root=root, pmconfig=None, nvidia_branch="580xx", no_load=False
        )
        with (
            patch.object(gpu_cli, "_build_plan", return_value=plan),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(gpu_cli, "_verify_nvidia", return_value=True),
            patch.object(gpu_cli, "_fall_back", return_value=True),
            patch.object(running_system, "in_chroot", return_value=True),
            patch.object(gpu_cli.subprocess, "run") as run,
        ):
            run.side_effect = [
                type("R", (), {"returncode": code})() for code in results
            ]
            code = gpu_cli._install(args)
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
            with patch.object(gpu_cli, "_fall_back_if_driverless"):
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
            patch.object(gpu_cli, "_fall_back_if_driverless") as fall_back,
            patch.object(term, "show_error") as error,
        ):
            code, commands = self._install(self._plan(), {"nvidia-utils"}, [0, 0, 1, 1])
        self.assertEqual((code, len(commands)), (term.EXIT_FAILED, 4))
        self.assertIn("nvidia-utils", error.call_args.args[0])
        fall_back.assert_called_once()

    def test_no_swap_when_the_new_driver_is_not_available(self):
        plan = self._plan()
        plan.unavailable = ["linux-xanmod-nvidia-580xx"]
        code, commands = self._install(plan, {"nvidia-utils"}, [])
        self.assertEqual(code, term.EXIT_FAILED)
        self.assertEqual(commands, [])

    def _remove(self, installed, pamac_code=0):
        with (
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(pamac, "run", return_value=pamac_code) as pamac_run,
            patch.object(gpu_cli, "_configure_as_root", return_value=0) as configure,
            patch.object(term, "show"),
            patch.object(term, "show_error"),
        ):
            code = gpu_cli._remove()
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
            patch.object(gpu_cli, "is_root", return_value=True),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(pamac, "run") as pamac_run,
            patch.object(term, "run_shown", return_value=True) as run,
            patch.object(gpu_cli, "_configure", return_value=0) as configure,
        ):
            self.assertEqual(gpu_cli._remove(), 0)
        pamac_run.assert_not_called()
        command = run.call_args.args[0]
        self.assertEqual(command[:3], ["pacman", "-Rn", "--noconfirm"])
        self.assertEqual(sorted(command[3:]), ["linux-big-nvidia-open", "nvidia-utils"])
        configure.assert_called_once_with()

    def _install_with_pamac(self, plan, installed, pamac_code=0):
        args = argparse.Namespace(
            root=None, pmconfig=None, nvidia_branch="580xx", no_load=False
        )
        with (
            patch.object(gpu_cli, "_build_plan", return_value=plan),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
            patch.object(pamac, "run", return_value=pamac_code) as pamac_run,
            patch.object(gpu_cli, "_configure_as_root", return_value=0) as configure,
            patch.object(gpu_cli, "_describe_plan"),
            patch.object(term, "show_error"),
            patch.object(gpu_cli.subprocess, "run") as run,
        ):
            code = gpu_cli._install_with_pamac(args)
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
                    gpu_cli.pacman,
                    "installed_versions",
                    side_effect=[installed_list(before), after],
                ),
                patch.object(
                    kernel_packages, "installed_kernels", return_value=["linux-big"]
                ),
                patch.object(pamac, "run", return_value=4),
                patch.object(term, "show_error") as error,
            ):
                self.assertEqual(gpu_cli._remove(), term.EXIT_FAILED)
            message = gpu_cli._(
                "Pamac installed or removed packages, but a later step failed."
            )
            self.assertEqual(error.call_args.args[0] == message, changed)

    def test_incomplete_driver_never_reaches_pamac(self):
        plan = self._plan()
        plan.unavailable = ["linux-xanmod-nvidia-580xx"]
        code, pamac_run, configure = self._install_with_pamac(plan, {"nvidia-utils"})
        self.assertEqual(code, term.EXIT_FAILED)
        pamac_run.assert_not_called()
        configure.assert_not_called()

    def test_only_live_media_keep_pacman(self):
        for live, root, expected in (
            (False, None, "_install_with_pamac"),
            (True, None, "_install"),
        ):
            args = argparse.Namespace(
                gpu_action="install",
                argv=["gpu", "install"],
                root=root,
                pmconfig=None,
                no_load=False,
            )
            with (
                TemporaryDirectory() as t,
                patch.object(
                    running_system, "LIVE_MARKER", Path(t) / ("x" if live else "-")
                ),
                patch.object(gpu_cli, "is_root", return_value=True),
                patch.object(
                    gpu_cli, "_install_with_pamac", return_value=0
                ) as pamac_run,
                patch.object(gpu_cli, "_install", return_value=0) as pacman,
            ):
                if live:
                    (Path(t) / "x").touch()
                gpu_cli.run(args)
            with self.subTest(live=live):
                called = {"_install_with_pamac": pamac_run, "_install": pacman}
                called.pop(expected).assert_called_once()
                called.popitem()[1].assert_not_called()

    def test_redirected_install_keeps_pacman(self):
        for root, pmconfig in (
            (Path("/mnt"), None),
            (None, Path("/opt/mhwd/pacman-mhwd.conf")),
        ):
            args = argparse.Namespace(
                gpu_action="install",
                argv=["gpu", "install"],
                root=root,
                pmconfig=pmconfig,
                no_load=False,
            )
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(gpu_cli, "is_root", return_value=True),
                patch.object(target_root, "refusal", return_value=None),
                patch.object(
                    gpu_cli, "_install_with_pamac", return_value=0
                ) as pamac_run,
                patch.object(gpu_cli, "_install", return_value=0) as pacman,
            ):
                gpu_cli.run(args)
            with self.subTest(root=root, pmconfig=pmconfig):
                pacman.assert_called_once()
                pamac_run.assert_not_called()

    def test_plan_json_names_install_and_replace(self):
        import io
        import json
        from contextlib import redirect_stdout

        plan = self._plan()
        plan.services = ["switcheroo-control.service"]
        args = argparse.Namespace(
            gpu_action="plan", json=True, root=None, pmconfig=None, no_load=False
        )
        out = io.StringIO()
        with (
            patch.object(gpu_cli, "_build_plan", return_value=plan),
            patch.object(
                gpu_cli.pacman,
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
        import io
        import json
        from contextlib import redirect_stdout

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
        with patch.object(gpu_cli.pacman, "removal_breaks", side_effect=unread):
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
            patch.object(gpu_cli, "_build_plan", return_value=self._nouveau_plan()),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(self.INSTALLED_470XX),
            ),
            patch.object(
                kernel_packages, "installed_kernels", return_value=self.KERNELS
            ),
        ):
            return gpu_cli.run(args)

    def _configure(self, installed, plan=None):

        plan = plan or gpu_plan.GpuPlan(services=["switcheroo-control.service"])
        with (
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(gpu_plan, "build_plan", return_value=plan) as build,
            patch.object(gpu_cli, "_set_up") as set_up,
            patch.object(gpu_cli, "_clean_up_nvidia") as clean_up,
            patch.object(gpu_cli, "_enable_services") as services,
            patch.object(term, "show"),
        ):
            code = gpu_cli._configure()
        return code, build, set_up, clean_up, services

    def test_configure_sets_up_the_installed_branch(self):
        code, build, set_up, clean_up, _services = self._configure(
            {"nvidia-580xx-utils", "linux-big-nvidia-580xx"}
        )
        self.assertEqual(code, 0)
        self.assertEqual(build.call_args.kwargs["nvidia_branch"], "580xx")
        set_up.assert_called_once()
        clean_up.assert_not_called()

    def test_configure_without_nvidia_cleans_up(self):
        code, _build, set_up, clean_up, services = self._configure({"mesa"})
        self.assertEqual(code, 0)
        set_up.assert_not_called()
        clean_up.assert_called_once_with(Path("/"), installed_list({"mesa"}))
        services.assert_called_once()

    def test_clean_up_removes_nvidia_files(self):
        from core import gpu_fallback

        with TemporaryDirectory() as t:
            root = Path(t)
            _with_display_managers(root, "lightdm")
            gpu_mode.apply_mode("nvidia", HYBRID, root)
            system_files.write_files({gpu_plan.NVIDIA_MODULES_LOAD: "nvidia\n"}, root)
            with (
                patch.object(term, "show"),
                patch.object(running_system, "LIVE_MARKER", root / "livefs-pkgs.txt"),
                patch.object(term, "run_shown") as run,
                patch.object(term, "show_note") as note,
                patch.object(gpu_fallback, "clear_persisted", return_value=[]),
            ):
                self.assertTrue(gpu_cli._clean_up_nvidia(root, {"mesa"}))
            self.assertFalse((root / gpu_plan.NVIDIA_MODULES_LOAD).exists())
            self.assertIsNone(gpu_mode.read_mode(root))
        # Another root's initramfs (a rescue system's --root): mkinitcpio here
        # would rebuild the running system's, so the caller is told instead.
        run.assert_not_called()
        self.assertIn(str(root), note.call_args.args[0])

    def test_live_media_never_rebuild_the_initramfs(self):
        """The live system boots the initramfs of its medium."""
        from core import gpu_fallback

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
                gpu_cli._apply_mode("integrated", Path("/"), live)
                gpu_cli._clean_up_nvidia(Path("/"), {"mesa"})
                gpu_cli._clear_persisted_fallback(Path("/"))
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
            patch.object(gpu_mode, "apply_mode", side_effect=changes),
            patch.object(term, "show"),
            patch.object(term, "show_error"),
            patch.object(term, "run_shown", return_value=False) as run,
        ):
            codes = [gpu_cli._apply_mode("integrated", Path("/"), False)]
            run.return_value = True
            codes += [
                gpu_cli._apply_mode("integrated", Path("/"), False) for _ in range(2)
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
        from core import gpu_fallback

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
                patch.object(gpu_cli, "_settle"),
                patch.object(term, "show"),
                patch.object(term, "show_error") as error,
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                with self.subTest("rebuild"):
                    self.assertTrue(initramfs.rebuild(True))
                    run.assert_called_with(["mkinitcpio", "-P"])
                    error.assert_called_once()
                with self.subTest("NVIDIA loaded back"):
                    gpu_cli._load_nvidia_back()
                    run.assert_called_with(["modprobe", "nvidia_drm"])
                with self.subTest("boot"):
                    self.assertEqual(gpu_cli._boot(), 0)
                    self.assertTrue(env.exists())
                with (
                    self.subTest("login screen on nouveau"),
                    patch.object(
                        gpu_fallback, "persist", side_effect=OSError("disk full")
                    ),
                    patch.object(gpu_cli, "_restart_display_manager") as restart,
                ):
                    gpu_cli._restart_without_nvidia("GSP failed", [nouveau])
                    restart.assert_called_once()

    def test_modeset_edit_needs_its_mark(self):
        """Without the mark a run stopped halfway leaves no trace: no edit."""
        from core import gpu_fallback

        own = gpu_fallback.ModesetSource(Path("/etc/modprobe.d/x.conf"), 1, "x")
        with TemporaryDirectory() as t:
            (Path(t) / "state").symlink_to(Path(t) / "missing")
            with (
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "state/owed"),
                patch.object(running_system, "cmdline_args", return_value=[]),
                patch.object(gpu_fallback, "modeset_off_sources", return_value=[own]),
                patch.object(gpu_fallback, "turn_modeset_on") as edit,
                self.assertRaises(OSError),
            ):
                gpu_cli._enable_modeset()
            edit.assert_not_called()

    def test_boot_only_marks_a_rebuild(self):
        """Guards: recovery: the boot unit's time limit would stop mkinitcpio
        halfway through the image."""
        stale = gpu_mode.ModeChange("hybrid", removed=[gpu_mode.MODE_MODPROBE])
        for owed_before, change in (
            (True, gpu_mode.ModeChange("hybrid")),
            (False, stale),
        ):
            with self.subTest(owed_before=owed_before):
                self._boot_marks(owed_before, change)

    def _boot_marks(self, owed_before, change):
        with TemporaryDirectory() as t:
            owed = Path(t) / "owed"
            if owed_before:
                owed.touch()
            with (
                patch.object(running_system, "LIVE_MARKER", Path(t) / "none"),
                patch.object(initramfs, "REBUILD_OWED", owed),
                patch.object(pci, "scan_pci", return_value=HYBRID),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(gpu_mode, "apply_mode", return_value=change),
                patch.object(gpu_cli.gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(term, "show"),
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                self.assertEqual(gpu_cli._boot(), 0)
            self.assertTrue(owed.exists())
        self.assertNotIn(["mkinitcpio", "-P"], [c.args[0] for c in run.call_args_list])

    def test_clean_up_stays_inside_the_target(self):
        """Guards: security refusal: a link in another system's tree resolves
        inside it, as in a chroot, never into the running system."""

        conf = "big-driver-manager-nvidia.conf"
        for kind in ("absolute", "double-slash", "dot-dot", "inside"):
            with TemporaryDirectory() as t, TemporaryDirectory() as host:
                root = Path(t)
                (Path(host) / conf).write_text("nvidia\n")
                inside = root / "usr/lib/modules-load.d"
                inside.mkdir(parents=True)
                (inside / conf).write_text("nvidia\n")
                link = root / "etc/modules-load.d"
                link.parent.mkdir(parents=True)
                link.symlink_to(
                    {
                        "absolute": host,
                        "double-slash": "/" + host,
                        "dot-dot": "../" * len(root.parts) + host.lstrip("/"),
                        "inside": "/usr/lib/modules-load.d",
                    }[kind]
                )
                with (
                    patch.object(term, "show"),
                    patch.object(
                        running_system, "LIVE_MARKER", root / "livefs-pkgs.txt"
                    ),
                ):
                    gpu_cli._clean_up_nvidia(root, {"mesa"})
                    removed_inside = not (inside / conf).exists()
                    written = system_files.write_files(
                        {gpu_plan.NVIDIA_MODULES_LOAD: "x\n"}, root
                    )
                with self.subTest(kind):
                    self.assertEqual((Path(host) / conf).read_text(), "nvidia\n")
                    self.assertEqual(removed_inside, kind == "inside")
                    self.assertTrue(written[0].is_relative_to(root))

    def test_link_to_the_same_text_is_replaced(self):
        """Guards: regression: a link whose target in the running system held
        the same text was kept, though inside the root it reads another file."""

        cases = (
            (gpu_mode.NVIDIA_PRIMARY_XORG, gpu_mode.NVIDIA_PRIMARY_XORG_TEXT),
            (gpu_plan.NVIDIA_MODULES_LOAD, gpu_plan.NVIDIA_MODULES_LOAD_TEXT),
        )
        for relative, text in cases:
            with TemporaryDirectory() as t, TemporaryDirectory() as host:
                root = Path(t)
                outside = Path(host) / "same.conf"
                outside.write_text(text)
                (root / relative).parent.mkdir(parents=True)
                (root / relative).symlink_to(outside)
                if relative == gpu_mode.NVIDIA_PRIMARY_XORG:
                    gpu_mode.apply_mode("nvidia", HYBRID, root)
                else:
                    system_files.write_files({relative: text}, root)
                with self.subTest(relative):
                    self.assertFalse((root / relative).is_symlink())
                    self.assertEqual((root / relative).read_text(), text)
                    self.assertEqual(outside.read_text(), text)

    def _mhwd_nvidia_root(self, root: Path) -> None:
        """What mhwd's video-nvidia-470xx profile leaves on an installed system."""
        for relative, text in (
            ("var/lib/mhwd/local/pci/video-nvidia-470xx/MHWDCONFIG", "NAME=x\n"),
            ("var/lib/mhwd/local/pci/video-linux/MHWDCONFIG", "NAME=y\n"),
            (
                "etc/modprobe.d/mhwd-gpu.conf",
                (
                    "##\n## Generated by mhwd\n##\n \nblacklist nouveau\n"
                    "blacklist ttm\nblacklist drm_kms_helper\nblacklist drm\n"
                    "options nvidia_drm modeset=1\noptions snd_hda_intel power_save=1\n"
                ),
            ),
            ("etc/modules-load.d/mhwd-gpu.conf", "##\n \nnvidia\nnvidia-drm\n"),
            ("etc/X11/mhwd.d/nvidia.conf", 'Section "Device"\n'),
        ):
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_text(text)
        link = root / "etc/X11/xorg.conf.d/90-mhwd.conf"
        link.parent.mkdir(parents=True)
        link.symlink_to("/etc/X11/mhwd.d/nvidia.conf")

    def test_clean_up_clears_mhwd_nvidia_settings(self):
        """mhwd's post_remove never runs when pacman removes the packages:
        its blacklist of nouveau and drm would leave no driver at all."""
        for installed, cleared in (
            ({"mesa"}, True),
            # mhwd's 390xx, which this program does not manage, still in use.
            ({"mesa", "nvidia-390xx-utils"}, False),
        ):
            with TemporaryDirectory() as t:
                root = Path(t)
                self._mhwd_nvidia_root(root)
                with (
                    patch.object(term, "show"),
                    patch.object(term, "show_note"),
                    patch.object(
                        running_system, "LIVE_MARKER", root / "livefs-pkgs.txt"
                    ),
                ):
                    gpu_cli._clean_up_nvidia(root, installed)
                modprobe = (root / "etc/modprobe.d/mhwd-gpu.conf").read_text()
                modules = (root / "etc/modules-load.d/mhwd-gpu.conf").read_text()
                gone = [
                    not (root / relative).exists()
                    and not (root / relative).is_symlink()
                    for relative in (
                        "etc/X11/mhwd.d/nvidia.conf",
                        "etc/X11/xorg.conf.d/90-mhwd.conf",
                        "var/lib/mhwd/local/pci/video-nvidia-470xx",
                    )
                ]
                with self.subTest(installed=sorted(installed)):
                    self.assertEqual(gone, [cleared] * 3)
                    self.assertEqual("nouveau" not in modprobe, cleared)
                    self.assertEqual("nvidia" not in modules, cleared)
                    # What mhwd did not write, and its other profile, stay.
                    self.assertIn("options snd_hda_intel power_save=1", modprobe)
                    self.assertTrue(
                        (root / "var/lib/mhwd/local/pci/video-linux").is_dir()
                    )

    def test_clear_mode_removes_every_mode_file(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            _with_display_managers(root, "lightdm")
            gpu_mode.apply_mode("nvidia", HYBRID, root)
            change = gpu_mode.clear_mode(root)
            self.assertTrue(change.needs_initramfs)
            self.assertIsNone(gpu_mode.read_mode(root))
            self.assertFalse((root / gpu_mode.LIGHTDM_DROPIN).exists())


class TestFallback(unittest.TestCase):
    def test_undriven_nvidia_cards_count_as_failed(self):
        from core import gpu_fallback

        cards = [
            PciDevice("a", "10de", "28a0", VGA, driver=None),
            PciDevice("b", "10de", "28a0", VGA, driver="nouveau"),  # waits for reboot
            PciDevice("c", "10de", "28a0", VGA, driver="nvidia"),
            PciDevice("d", "8086", "a7a0", VGA, driver=None),
            PciDevice("e", "10de", "22be", 0x040300, driver=None),  # HDMI audio
            PciDevice("f", "10de", "2182", VGA, driver="nvidia"),  # no DRM device
        ]
        with TemporaryDirectory() as t:
            pci_run, modeset = Path(t) / "pci", Path(t) / "modeset"
            (pci_run / "c" / "drm" / "card1").mkdir(parents=True)
            (pci_run / "f").mkdir()
            # Without modesetting nvidia_drm registers its device even for a
            # GPU that failed to start: the missing card means something only
            # with modesetting on.
            for value, expected in (("Y", ["a", "f"]), ("N", ["a"])):
                modeset.write_text(value + "\n")
                found = gpu_fallback.undriven_nvidia(cards, pci_run, modeset)
                with self.subTest(modeset=value):
                    self.assertEqual([d.slot for d in found], expected)

    def test_video_problem_names_the_cause(self):
        from core import gpu_fallback

        nvidia = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nouveau")]
        intel = [PciDevice("0000:00:02.0", "8086", "a7a0", VGA, driver="i915")]
        back = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver="nvidia")]
        same, mismatch = ("620.70.06", "620.70.06"), ("620.70.06", "580.196.07")
        # devices, (module, userspace), fallback, safe video, firmware gone -> problem
        cases = (
            (nvidia, (None, "620.70.06"), True, False, False, "nvidia-module-missing"),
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
            # A modinfo that cannot tell names no problem with the module.
            failed = patch.object(
                gpu_fallback.subprocess,
                "run",
                side_effect=subprocess.TimeoutExpired("modinfo", 10),
            )
            with TemporaryDirectory() as t, failed:
                marker, safe_video = Path(t) / "fallback", Path(t) / "safe-video.env"
                if fallback:
                    marker.write_text("GSP failed\n")
                if safe:
                    safe_video.write_text("LIBGL_ALWAYS_SOFTWARE=1\n")
                problem = gpu_fallback.video_problem(
                    devices,
                    None if versions is OSError else versions,
                    marker,
                    safe_video,
                    Path(t) / "drm",
                    firmware,
                    root=Path(t),
                )
            with self.subTest(versions=versions, fallback=fallback, firmware=firmware):
                self.assertEqual(problem, expected)

    def test_modeset_off_on_screen_card_only(self):
        from core import gpu_fallback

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
            with (
                TemporaryDirectory() as t,
                patch.object(gpu_fallback, "MODPROBE_DIRS", ()),
                patch.object(gpu_fallback, "MODPROBE_PACKAGE_DIRS", ()),
            ):
                modeset = Path(t) / "modeset"
                if value is not None:
                    modeset.write_text(value + "\n")
                problem = gpu_fallback.video_problem(
                    devices,
                    same,
                    Path(t) / "fallback",
                    Path(t) / "safe-video.env",
                    Path(t) / "drm",
                    False,
                    modeset,
                    wayland,
                    Path(t),
                    cmdline,
                )
            with self.subTest(
                hybrid=len(devices) > 1, modeset=value, wayland=wayland, cmdline=cmdline
            ):
                self.assertEqual(problem, expected)

    def test_modeset_off_lines_commented_with_copy(self):
        from core import gpu_fallback

        with TemporaryDirectory() as t:
            etc, usr = Path(t) / "etc", Path(t) / "usr"
            etc.mkdir()
            usr.mkdir()
            conf = etc / "zz-old.conf"
            original = (
                "blacklist foo\r\n"
                "options nvidia-drm modeset=0 fbdev=1\r\n"
                "options nvidia_drm modeset=off\r\n"
            )
            conf.write_text(original, newline="")
            conf.chmod(0o600)
            continued = etc / "continued.conf"
            # kmod joins the lines with nothing between: fbdev=1.
            continued.write_text("options nvidia_drm modeset=0 fbdev=\\\n1\n")
            (etc / "zz-old.conf.bak").write_text("the administrator's own copy\n")
            (etc / "nvidia.conf").write_text("options nvidia_drm modeset=1\n")
            # Shadowed by the administrator's file of the same name.
            (usr / "nvidia.conf").write_text("options nvidia_drm modeset=0\n")
            (usr / "pkg.conf").write_text("options nvidia_drm modeset=N\n")
            cmdline = ["quiet", "nvidia_drm.modeset=0"]
            found = gpu_fallback.modeset_off_sources(cmdline, (etc, usr))
            self.assertEqual(
                [(s.path, s.line, s.lines) for s in found],
                [
                    (None, 0, 1),
                    (continued, 1, 2),
                    (conf, 2, 1),
                    (conf, 3, 1),
                    (usr / "pkg.conf", 1, 1),
                ],
            )
            with patch.object(gpu_fallback, "MODPROBE_DIRS", (etc,)):
                self.assertEqual(
                    [gpu_fallback.editable(s) for s in found],
                    [False, True, True, True, False],
                )
                _, copy = gpu_fallback.turn_modeset_on(found[1:4])
            self.assertEqual(
                conf.read_bytes().decode(),
                "blacklist foo\r\n"
                "# options nvidia-drm modeset=0 fbdev=1\r\n"
                "options nvidia-drm fbdev=1\r\n"
                "# options nvidia_drm modeset=off\r\n",
            )
            self.assertEqual(
                continued.read_text(),
                "# options nvidia_drm modeset=0 fbdev=\\\n# 1\n"
                "options nvidia_drm fbdev=1\n",
            )
            self.assertEqual(copy.name, "zz-old.conf.bak1")
            self.assertEqual(copy.read_bytes().decode(), original)
            self.assertEqual(stat.S_IMODE(conf.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
            self.assertIn("own copy", (etc / "zz-old.conf.bak").read_text())

    def test_modeset_edit_refuses_other_sources(self):
        from core import gpu_fallback

        with TemporaryDirectory() as t:
            etc = Path(t)
            conf = etc / "nvidia.conf"
            conf.write_text("options nvidia_drm modeset=0\n")
            text = "options nvidia_drm modeset=0"
            link = etc / "link.conf"
            link.symlink_to(conf)
            # link, kernel argument, package file, a line gone since it was read
            for refused in (
                gpu_fallback.ModesetSource(link, 1, text),
                gpu_fallback.ModesetSource(None, 0, "nvidia_drm.modeset=0"),
                gpu_fallback.ModesetSource(Path("/usr/lib/modprobe.d/x.conf"), 1, text),
                gpu_fallback.ModesetSource(conf, 9, text),
            ):
                with (
                    patch.object(gpu_fallback, "MODPROBE_DIRS", (etc,)),
                    self.subTest(refused=refused),
                    self.assertRaises(ValueError),
                ):
                    gpu_fallback.turn_modeset_on([refused])
            self.assertEqual(conf.read_text(), text + "\n")

    def test_enable_modeset_needs_editable_setting(self):
        from core import gpu_fallback

        package = gpu_fallback.ModesetSource(Path("/usr/lib/modprobe.d/x.conf"), 1, "x")
        own = gpu_fallback.ModesetSource(Path("/etc/modprobe.d/x.conf"), 1, "x")
        # sources, rebuild owed by an earlier run -> exit code, rebuild(needed)
        for sources, owed, code, rebuilt in (
            ([], False, term.EXIT_FAILED, None),
            ([package], False, term.EXIT_FAILED, None),
            ([own], False, term.EXIT_OK, True),
            ([], True, term.EXIT_OK, False),
        ):
            with (
                TemporaryDirectory() as t,
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed") as owed_file,
                patch.object(running_system, "cmdline_args", return_value=[]),
                patch.object(
                    gpu_cli.gpu_fallback, "modeset_off_sources", return_value=sources
                ),
                patch.object(
                    gpu_cli.gpu_fallback, "turn_modeset_on", return_value=[Path("/b")]
                ),
                patch.object(initramfs, "rebuild", return_value=True) as rebuild,
            ):
                if owed:
                    owed_file.touch()
                with self.subTest(sources=[str(s.path) for s in sources], owed=owed):
                    self.assertEqual(gpu_cli._enable_modeset(), code)
                    called = rebuild.call_args.args[0] if rebuild.called else None
                    self.assertEqual(called, rebuilt)

    def test_enable_modeset_owes_rebuild_before_editing(self):
        from core import gpu_fallback

        own = gpu_fallback.ModesetSource(Path("/etc/modprobe.d/x.conf"), 1, "x")
        with (
            TemporaryDirectory() as t,
            patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
            patch.object(running_system, "cmdline_args", return_value=[]),
            patch.object(
                gpu_cli.gpu_fallback, "modeset_off_sources", return_value=[own]
            ),
            patch.object(
                gpu_cli.gpu_fallback, "turn_modeset_on", side_effect=OSError("gone")
            ),
        ):
            self.assertEqual(gpu_cli._enable_modeset(), term.EXIT_FAILED)
            self.assertTrue((Path(t) / "owed").exists())

    def test_nvidia_vulkan_hidden_without_nvidia_card(self):
        from core import gpu_fallback

        on_nvidia = [PciDevice("0000:01:00.0", "10de", "2182", VGA, True, "nvidia")]
        on_nouveau = [PciDevice("0000:01:00.0", "10de", "2182", VGA, True, "nouveau")]
        # devices, NVIDIA ICD installed -> hidden
        for devices, installed, hidden in (
            (on_nouveau, True, True),
            (on_nvidia, True, False),
            (on_nouveau, False, False),
        ):
            with TemporaryDirectory() as t:
                env, icd = Path(t) / "nvidia-vulkan.env", Path(t) / "nvidia_icd.json"
                env.write_text("left from an earlier boot\n")
                if installed:
                    icd.touch()
                result = gpu_fallback.hide_unused_nvidia_vulkan(devices, env, icd)
                with self.subTest(driver=devices[0].driver, installed=installed):
                    self.assertEqual(result, hidden)
                    self.assertEqual(env.exists(), hidden)
                    if hidden:
                        self.assertIn(
                            "VK_LOADER_DRIVERS_DISABLE=nvidia_icd.json", env.read_text()
                        )

    def test_firmware_framebuffer_only_is_no_driver(self):
        from core import gpu_fallback

        for drivers, expected in (
            (["simple-framebuffer"], True),
            (["simple-framebuffer", "nouveau"], False),
            ([], False),
        ):
            with TemporaryDirectory() as t:
                drm = Path(t) / "drm"
                for index, driver in enumerate(drivers):
                    (Path(t) / driver).mkdir()
                    (drm / f"card{index}" / "device").mkdir(parents=True)
                    (drm / f"card{index}" / "device" / "driver").symlink_to(
                        Path(t) / driver
                    )
                    (drm / f"card{index}-HDMI-A-1").mkdir()
                with self.subTest(drivers=drivers):
                    self.assertEqual(gpu_fallback.firmware_only(drm), expected)

    def test_set_up_skips_nouveau_card(self):

        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
            load=[["modprobe", "nvidia_drm"], ["modprobe", "wl"]],
        )
        for driver, loaded, verified in (
            ("nouveau", [["modprobe", "wl"]], 0),
            (None, [["modprobe", "nvidia_drm"], ["modprobe", "wl"]], 1),
        ):
            card = [PciDevice("0000:01:00.0", "10de", "2182", VGA, driver=driver)]
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value=None),
                patch.object(pci, "scan_pci", return_value=card),
                patch.object(system_files, "write_files", return_value=[]),
                patch.object(gpu_cli, "_clear_persisted_fallback", return_value=True),
                patch.object(gpu_cli, "_enable_services"),
                patch.object(gpu_cli, "_load_modules") as load,
                patch.object(gpu_cli, "_verify_nvidia") as verify,
            ):
                gpu_cli._set_up(plan, Path("/"))
            with self.subTest(driver=driver):
                load.assert_called_once_with(loaded)
                self.assertEqual(verify.call_count, verified)

    def test_nvidia_versions_from_module_and_library(self):
        from core import gpu_fallback

        modinfo = subprocess.CompletedProcess([], 0, stdout="620.70.06\n")
        with (
            TemporaryDirectory() as t,
            patch("core.gpu_fallback.subprocess.run", return_value=modinfo),
        ):
            libraries = Path(t)
            (libraries / "libnvidia-glcore.so.580.196.07").touch()
            self.assertEqual(
                gpu_fallback.nvidia_versions(libraries),
                ("620.70.06", "580.196.07"),
            )

    def test_fallback_commands(self):
        from core import gpu_fallback

        plain = gpu_fallback.fallback_commands(["quiet"])
        self.assertEqual(plain[0][:2], ["modprobe", "-r"])
        self.assertIn("nvidia", plain[0])
        self.assertEqual(plain[-1], ["modprobe", "nouveau"])
        biglinux = gpu_fallback.fallback_commands(["nouveau.modeset=0"])
        self.assertEqual(
            biglinux[-2:],
            [["modprobe", "-r", "nouveau"], ["modprobe", "nouveau", "modeset=1"]],
        )

    def test_module_blacklist_forbids_the_fallback_modprobe_blacklist_does_not(self):
        from core import gpu_fallback

        self.assertTrue(
            gpu_fallback.nouveau_forbidden(["module_blacklist=nouveau,nova_core"])
        )
        self.assertFalse(
            gpu_fallback.nouveau_forbidden(["modprobe.blacklist=nouveau,nova_core"])
        )
        self.assertFalse(gpu_fallback.nouveau_forbidden(["module_blacklist=nvidia"]))

    def test_nvidia_kept_off_on_purpose(self):
        from core import gpu_fallback

        blacklisted = ["nomodeset", "module_blacklist=nvidia,nvidia_drm"]
        self.assertTrue(gpu_fallback.nvidia_forbidden(blacklisted))
        self.assertFalse(gpu_fallback.nvidia_forbidden(["modprobe.blacklist=nvidia"]))
        self.assertFalse(gpu_fallback.nvidia_forbidden(["module_blacklist=nvidia_uvm"]))

    def test_fall_back_runs_the_commands_and_records_why(self):
        from core import gpu_fallback

        with TemporaryDirectory() as t:
            marker = Path(t) / "nvidia-fallback"
            with (
                patch.object(running_system, "cmdline_args", return_value=["quiet"]),
                patch.object(gpu_fallback, "MARKER", marker),
                patch.object(gpu_cli.subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertTrue(gpu_cli._fall_back("GSP failed"))
            commands = [c.args[0] for c in run.call_args_list]
            self.assertIn(["modprobe", "nouveau"], commands)
            self.assertEqual(gpu_fallback.recorded(marker), "GSP failed")

    def test_fall_back_refuses_when_nouveau_is_forbidden(self):
        with (
            patch.object(
                running_system,
                "cmdline_args",
                return_value=["module_blacklist=nouveau"],
            ),
            patch.object(gpu_cli.subprocess, "run") as run,
        ):
            self.assertFalse(gpu_cli._fall_back("x"))
        run.assert_not_called()

    def test_failed_live_install_falls_back(self):

        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"],
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
        )
        args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
        with (
            patch.object(gpu_cli, "_build_plan", return_value=plan),
            patch.object(
                gpu_cli.pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(gpu_cli, "_fall_back_if_driverless") as fall_back,
            patch.object(gpu_cli.subprocess, "run") as run,
        ):
            run.return_value.returncode = 1
            self.assertEqual(gpu_cli._install(args), term.EXIT_FAILED)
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
            ([working, NVIDIA], True),
            ([NVIDIA, kepler], True),
            ([working], False),
        ):
            with (
                self.subTest(devices=devices),
                patch.object(
                    gpu_cli.gpu_fallback, "NVIDIA_DRM_MODESET", Path("/nonexistent")
                ),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=chips
                ),
                patch.object(gpu_cli, "_fall_back") as fall_back,
            ):
                gpu_cli._fall_back_if_driverless("the install failed")
                self.assertEqual(fall_back.called, falls_back)

    def test_vulkan_setting_follows_a_driver_change(self):
        """The driver of the card changes while the system runs: the next
        login must read the setting of the driver that has it now."""

        nouveau = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        working = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nvidia")
        plan = gpu_plan.GpuPlan(nvidia=nvidia_branches.NvidiaChoice(branch="current"))

        def set_up(load, root="/"):
            gpu_cli._set_up(plan, Path(root), load=load)

        def failed_install():
            gpu_cli._fall_back_if_driverless("the install failed")

        for name, change, card, before, after in (
            ("nouveau after set-up", lambda: set_up(True), nouveau, False, True),
            ("NVIDIA after set-up", lambda: set_up(True), working, True, False),
            ("the package hook", lambda: set_up(False), nouveau, False, True),
            ("a chroot", lambda: set_up(False), nouveau, False, False),
            ("another root", lambda: set_up(False, "/mnt"), nouveau, False, False),
            ("nouveau after a failure", failed_install, nouveau, False, True),
            ("NVIDIA after a failure", failed_install, working, True, False),
        ):
            with TemporaryDirectory() as t, self.subTest(name):
                env = Path(t) / "nvidia-vulkan.env"
                if before:
                    env.touch()
                with (
                    patch.object(gpu_cli.gpu_fallback, "NVIDIA_VULKAN_ENV", env),
                    patch.object(gpu_cli.gpu_fallback, "NVIDIA_ICD", Path(t)),
                    patch.object(
                        gpu_cli.gpu_fallback, "NVIDIA_DRM_MODESET", Path("/nonexistent")
                    ),
                    patch.object(pci, "scan_pci", return_value=[card]),
                    patch.object(
                        gpu_cli.pacman,
                        "installed_versions",
                        return_value=installed_list({"mesa"}),
                    ),
                    patch.object(system_files, "write_files", return_value=[]),
                    patch.object(
                        running_system, "in_chroot", return_value=name == "a chroot"
                    ),
                    patch.object(
                        gpu_cli, "_clear_persisted_fallback", return_value=True
                    ),
                    patch.object(gpu_cli, "_integrated_mode", return_value=False),
                    patch.object(gpu_cli, "_settle"),
                    patch.object(term, "show"),
                ):
                    change()
                self.assertEqual(env.exists(), after)

    def test_driver_that_does_not_take_the_card_falls_back(self):
        driverless = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=None)]
        with (
            patch.object(gpu_cli, "_settle"),
            patch.object(pci, "scan_pci", return_value=driverless),
            patch.object(running_system, "cmdline_args", return_value=["quiet"]),
            patch.object(gpu_cli, "_fall_back") as fall_back,
        ):
            self.assertFalse(gpu_cli._verify_nvidia("current"))
        self.assertIn("0000:01:00.0", fall_back.call_args.args[0])

    def test_boot_keeps_nvidia_beside_an_unsupported_card(self):
        """An old card the installed branch does not drive stays without a
        driver on every boot; only the branch's own cards count as failed."""

        chips = {
            "28a0": nvidia_branches.NvidiaChip("28a0", "RTX 4060", None, frozenset()),
            "1004": nvidia_branches.NvidiaChip(
                "1004", "GTX 780", "470.xx", frozenset()
            ),
        }

        def cards(ada, kepler):
            return [
                PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=ada),
                PciDevice("0000:02:00.0", "10de", "1004", VGA, driver=kepler),
            ]

        second_ada = PciDevice("0000:03:00.0", "10de", "28a0", VGA)
        for name, devices, table, falls_back in (
            ("unsupported card", cards("nvidia", None), chips, False),
            ("supported card failed", cards(None, None), chips, True),
            ("two supported", [*cards("nvidia", None), second_ada], chips, True),
            ("unsupported alone", cards(None, None)[1:], chips, True),
            ("NVIDIA's table missing", cards("nvidia", None), {}, True),
        ):
            with (
                self.subTest(name),
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(
                    gpu_cli.gpu_fallback, "NVIDIA_DRM_MODESET", Path("/nonexistent")
                ),
                patch.object(gpu_cli, "_settle"),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=table
                ),
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value=None),
                patch.object(running_system, "cmdline_args", return_value=["quiet"]),
                patch.object(gpu_cli.gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(gpu_cli, "_fall_back") as fall_back,
            ):
                gpu_cli._boot()
                self.assertEqual(fall_back.called, falls_back)

    def test_connector_that_left_is_no_screen(self):
        """Unloading a driver takes its connectors while they are read."""
        from core import gpu_fallback

        card = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        with TemporaryDirectory() as t:
            drm = Path(t, card.slot, "drm", "card0")
            (drm / "card0-DP-1" / "status").mkdir(parents=True)
            with patch.object(gpu_fallback, "PCI_DEVICES", Path(t)):
                self.assertFalse(gpu_fallback.has_screen([card]))
                (drm / "card0-HDMI-A-1").mkdir()
                (drm / "card0-HDMI-A-1" / "status").write_text("connected\n")
                self.assertTrue(gpu_fallback.has_screen([card]))

    def test_nvidia_blacklisted_boot_is_no_driver_failure(self):
        driverless = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=None)]
        with (
            patch.object(gpu_cli, "_settle"),
            patch.object(pci, "scan_pci", return_value=driverless),
            patch.object(
                running_system, "cmdline_args", return_value=["module_blacklist=nvidia"]
            ),
            patch.object(gpu_cli, "_fall_back") as fall_back,
        ):
            self.assertTrue(gpu_cli._verify_nvidia("current"))
        fall_back.assert_not_called()

    def test_boot_checks_the_installed_driver_unless_integrated(self):
        driverless = [
            INTEL,
            PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=None),
        ]
        for mode, expected in (("hybrid", 1), ("integrated", 0)):
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=driverless),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value=mode),
                patch.object(gpu_cli, "_verify_nvidia") as verify,
            ):
                gpu_cli._boot()
            with self.subTest(mode=mode):
                self.assertEqual(verify.call_count, expected)

    def test_boot_writes_the_vulkan_setting(self):
        nouveau = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        with TemporaryDirectory() as t:
            env = Path(t) / "nvidia-vulkan.env"
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=[nouveau]),
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value=None),
                patch.object(gpu_cli.gpu_fallback, "NVIDIA_VULKAN_ENV", env),
                patch.object(gpu_cli.gpu_fallback, "NVIDIA_ICD", Path(t)),
            ):
                self.assertEqual(gpu_cli._boot(), 0)
            self.assertTrue(env.exists())

    def test_boot_mode_request_honoured_only_live(self):
        for live, expected in ((False, []), (True, ["nvidia"])):
            with (
                TemporaryDirectory() as t,
                patch.object(
                    running_system, "LIVE_MARKER", Path(t) if live else Path(t) / "-"
                ),
                patch.object(pci, "scan_pci", return_value=HYBRID),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value="hybrid"),
                patch.object(
                    running_system, "cmdline_args", return_value=["bdm.gpu=nvidia"]
                ),
                patch.object(gpu_cli, "_apply_mode", return_value=0) as apply_mode,
            ):
                gpu_cli._boot()
            with self.subTest(live=live):
                self.assertEqual(
                    [c.args[0] for c in apply_mode.call_args_list], expected
                )

    def test_unread_packages_are_no_answer(self):
        """pacman failing never reads as a computer without the NVIDIA driver."""
        card = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
        for argv, root in (
            (["install", "--free"], False),
            (["install", "--no-load"], True),
            (["remove"], False),
            (["configure"], True),
            (["status", "--json"], False),
            (["plan"], False),
            (["boot"], True),
        ):
            parser = argparse.ArgumentParser()
            gpu_cli.add_parser(parser.add_subparsers())
            args = parser.parse_args(["gpu", *argv])
            with (
                self.subTest(argv=argv),
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(gpu_cli, "is_root", return_value=root),
                patch.object(pci, "scan_pci", return_value=[card]),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    side_effect=CommandError("unread"),
                ),
                patch.object(
                    gpu_cli.gpu_fallback, "undriven_nvidia", return_value=[card]
                ),
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value="hybrid"),
                patch.object(gpu_cli, "_hide_unused_nvidia_vulkan"),
                patch.object(gpu_cli, "_build_plan") as plan,
                patch.object(gpu_plan, "build_plan") as configured,
                patch.object(gpu_cli, "_clean_up_nvidia") as clean_up,
                patch.object(gpu_cli, "_fall_back") as fall_back,
                patch.object(term, "show") as shown,
                patch.object(term, "show_error") as error,
            ):
                try:
                    code = gpu_cli.run(args)
                    error.assert_called_once_with("unread")
                except CommandError:  # the executable prints it and exits 1
                    code = term.EXIT_FAILED
                self.assertEqual(code, term.EXIT_FAILED)
                for call in (plan, configured, clean_up, fall_back, shown):
                    call.assert_not_called()

    def test_unread_packages_still_leave_a_card_with_a_driver(self):
        undriven = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
        working = PciDevice("0000:02:00.0", "10de", "28a0", VGA, driver="nvidia")
        args = argparse.Namespace(root=None, pmconfig=None, no_load=False)
        for devices, falls_back in (([undriven], True), ([undriven, working], False)):
            with (
                self.subTest(devices=devices),
                patch.object(
                    gpu_cli.gpu_fallback, "NVIDIA_DRM_MODESET", Path("/nonexistent")
                ),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    gpu_cli.pacman,
                    "installed_versions",
                    side_effect=CommandError("unread"),
                ),
                patch.object(nvidia_branches, "load_supported_gpus", return_value=[]),
                patch.object(gpu_cli, "_hide_unused_nvidia_vulkan"),
                patch.object(gpu_cli, "_build_plan") as plan,
                patch.object(gpu_cli, "_fall_back") as fall_back,
            ):
                self.assertEqual(gpu_cli._install(args), term.EXIT_FAILED)
                plan.assert_not_called()
                self.assertEqual(fall_back.called, falls_back)

    def test_boot_skips_pacman_without_undriven_nvidia(self):
        for driver in (None, "nvidia", "nouveau"):
            devices = [INTEL]
            if driver:
                devices.append(
                    PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=driver)
                )
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(
                    gpu_cli.gpu_fallback, "NVIDIA_DRM_MODESET", Path("/nonexistent")
                ),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(gpu_cli.pacman, "installed_versions") as installed,
                patch.object(gpu_cli.gpu_mode, "read_mode", return_value="hybrid"),
            ):
                gpu_cli._boot()
            with self.subTest(driver=driver):
                installed.assert_not_called()


class TestPrimeScripts(unittest.TestCase):
    PROVIDERS = (
        "Providers: number : 2\n"
        "Provider 0: id: 0x1b8 cap: 0x1, Source Output crtcs: 4 outputs: 1 "
        "associated providers: 0 name:NVIDIA-0\n"
        "Provider 1: id: 0x45 cap: 0xf, Source Output, Sink Output crtcs: 3 outputs: 2 "
        "associated providers: 0 name:Unknown AMD Radeon GPU @ pci:0000:05:00.0\n"
    )

    def _fake_bin(self, tmp: Path) -> Path:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        xrandr = bin_dir / "xrandr"
        xrandr.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> "{tmp}/xrandr.log"\n'
            f'[ "$1" = --listproviders ] && cat "{tmp}/providers"\n'
            "exit 0\n"
        )
        xrandr.chmod(xrandr.stat().st_mode | stat.S_IEXEC)
        (tmp / "providers").write_text(self.PROVIDERS)
        return bin_dir

    def test_uses_provider_ids_not_names(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            env = dict(
                os.environ,
                PATH=f"{self._fake_bin(tmp)}:{os.environ['PATH']}",
                XDG_SESSION_TYPE="x11",
            )
            subprocess.run(["sh", str(SHARE / "prime-xrandr.sh")], env=env, check=True)
            log = (tmp / "xrandr.log").read_text().splitlines()
        self.assertIn("--setprovideroutputsource 0x45 0x1b8", log)
        self.assertIn("--auto", log)

    def test_does_nothing_on_wayland(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            env = dict(
                os.environ,
                PATH=f"{self._fake_bin(tmp)}:{os.environ['PATH']}",
                XDG_SESSION_TYPE="wayland",
            )
            subprocess.run(["sh", str(SHARE / "prime-xrandr.sh")], env=env, check=True)
            self.assertFalse((tmp / "xrandr.log").exists())

    def test_lightdm_wrapper_chains_the_previous_setup_script(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            conf_d = tmp / "lightdm/lightdm.conf.d"
            conf_d.mkdir(parents=True)
            previous = tmp / "sync-wallpaper"
            previous.write_text(f'#!/bin/sh\necho ran > "{tmp}/previous.log"\n')
            previous.chmod(0o755)
            (conf_d / "99-comm-sync-wallpaper.conf").write_text(
                f"[Seat:*]\ndisplay-setup-script={previous}\n"
            )
            # The checkout's wrapper, not the host's installed copy: without
            # its self-exclusion it would run itself instead of the previous.
            wrapper = SHARE / "prime-xrandr-lightdm.sh"
            (conf_d / "zz-big-driver-manager-prime.conf").write_text(
                gpu_mode.LIGHTDM_DROPIN_TEXT.replace(
                    gpu_mode.PRIME_SCRIPT_LIGHTDM, str(wrapper)
                )
            )
            env = dict(
                os.environ,
                BDM_LIGHTDM_DIR=str(tmp / "lightdm"),
                BDM_PRIME_SCRIPT="true",
            )
            subprocess.run(["sh", str(wrapper)], env=env, check=True, timeout=20)
            self.assertEqual((tmp / "previous.log").read_text().strip(), "ran")

    def _lightdm_wrapper_runs(self, tmp: Path, setup_scripts: dict, executable=True):
        """Run the checkout's wrapper with ``setup_scripts`` (conf file name:
        script name) in lightdm.conf.d; the scripts it ran, in order."""
        conf_d = tmp / "lightdm/lightdm.conf.d"
        conf_d.mkdir(parents=True)
        log = tmp / "ran.log"
        for name in ("prime", *setup_scripts.values()):
            script = tmp / name
            script.write_text(f'#!/bin/sh\necho {name} >> "{log}"\n')
            script.chmod(0o755 if executable or name == "prime" else 0o644)
        for conf, name in setup_scripts.items():
            (conf_d / conf).write_text(f"[Seat:*]\ndisplay-setup-script={tmp / name}\n")
        wrapper = SHARE / "prime-xrandr-lightdm.sh"
        (conf_d / "zz-big-driver-manager-prime.conf").write_text(
            gpu_mode.LIGHTDM_DROPIN_TEXT.replace(
                gpu_mode.PRIME_SCRIPT_LIGHTDM, str(wrapper)
            )
        )
        env = dict(
            os.environ,
            BDM_LIGHTDM_DIR=str(tmp / "lightdm"),
            BDM_PRIME_SCRIPT=str(tmp / "prime"),
        )
        subprocess.run(["sh", str(wrapper)], env=env, check=True, timeout=20)
        return log.read_text().split() if log.exists() else []

    def test_lightdm_wrapper_sets_prime_up_first(self):
        with TemporaryDirectory() as t:
            ran = self._lightdm_wrapper_runs(Path(t), {"50-sync.conf": "sync"})
        self.assertEqual(ran, ["prime", "sync"])

    def test_lightdm_wrapper_chains_the_last_setting(self):
        # LightDM reads lightdm.conf.d in order: the last setting is in force.
        setup_scripts = {"50-early.conf": "early", "60-late.conf": "late"}
        with TemporaryDirectory() as t:
            ran = self._lightdm_wrapper_runs(Path(t), setup_scripts)
        self.assertEqual(ran, ["prime", "late"])

    def test_lightdm_wrapper_skips_unrunnable_previous(self):
        # check=True: as display-setup-script the wrapper must exit 0.
        with TemporaryDirectory() as t:
            ran = self._lightdm_wrapper_runs(
                Path(t), {"50-sync.conf": "sync"}, executable=False
            )
        self.assertEqual(ran, ["prime"])


if __name__ == "__main__":
    unittest.main()
