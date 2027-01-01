"""core.gpu_setup: the system files, modules and services of a driver."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    gpu_fallback,
    gpu_install,
    gpu_mode,
    gpu_plan,
    gpu_setup,
    initramfs,
    kernel_packages,
    mhwd_leftovers,
    nvidia_branches,
    nvidia_modeset,
    pacman,
    pci,
    running_system,
    system_files,
    term,
)
from core.pci import PciDevice
from gpu_fakes import (
    ADA,
    BROADCOM,
    CHIPS,
    HYBRID,
    INTEL,
    ON_NVIDIA,
    VGA,
    with_display_managers,
)
from package_fakes import installed_list, repository_list

REPO = {
    "nvidia-utils",
    "nvidia-settings",
    "linux-big-nvidia-open",
    "nvidia-580xx-utils",
    "nvidia-580xx-settings",
    "linux-big-nvidia-580xx",
}


class TestSetUp(unittest.TestCase):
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
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(pci, "scan_pci", return_value=card),
                patch.object(system_files, "write_files", return_value=[]),
                patch.object(gpu_fallback, "let_nvidia_try_again", return_value=True),
                patch.object(gpu_setup, "_enable_services"),
                patch.object(gpu_setup, "_load_modules") as load,
                patch.object(gpu_fallback, "verify_nvidia") as verify,
            ):
                gpu_setup.set_up(plan, Path("/"))
            with self.subTest(driver=driver):
                load.assert_called_once_with(loaded)
                self.assertEqual(verify.call_count, verified)

    def test_vulkan_setting_follows_a_driver_change(self):
        """The driver of the card changes while the system runs: the next
        login must read the setting of the driver that has it now."""
        nouveau = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        working = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nvidia")
        plan = gpu_plan.GpuPlan(nvidia=nvidia_branches.NvidiaChoice(branch="current"))

        def set_up(load, root="/"):
            gpu_setup.set_up(plan, Path(root), load=load)

        def failed_install():
            gpu_install._fall_back_if_driverless("the install failed")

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
                    patch.object(gpu_fallback, "NVIDIA_VULKAN_ENV", env),
                    patch.object(gpu_fallback, "NVIDIA_ICD", Path(t)),
                    patch.object(nvidia_modeset, "PARAMETER", Path("/nonexistent")),
                    patch.object(pci, "scan_pci", return_value=[card]),
                    patch.object(
                        pacman,
                        "installed_versions",
                        return_value=installed_list({"mesa"}),
                    ),
                    patch.object(system_files, "write_files", return_value=[]),
                    patch.object(
                        running_system, "in_chroot", return_value=name == "a chroot"
                    ),
                    patch.object(
                        gpu_fallback, "let_nvidia_try_again", return_value=True
                    ),
                    patch.object(gpu_setup, "_integrated_mode", return_value=False),
                    patch.object(gpu_fallback, "settle"),
                    patch.object(term, "show"),
                ):
                    change()
                self.assertEqual(env.exists(), after)

    def test_applying_integrated_unloads_nvidia_now(self):
        with (
            patch.object(pci, "scan_pci", return_value=[INTEL, ADA]),
            patch.object(term, "run_shown", return_value=True) as run,
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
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
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(gpu_mode, "apply_mode") as apply_mode,
        ):
            apply_mode.return_value = gpu_mode.ModeChange(mode="integrated")
            gpu_setup.apply_mode("integrated", Path("/mnt"), live=False)
        self.assertNotIn("modprobe", [c.args[0][0] for c in run.call_args_list])

    def test_modes_that_steer_nvidia_need_its_driver(self):
        for mode, installed, code in (
            ("nvidia", {"mesa"}, term.EXIT_USAGE),
            ("integrated", {"mesa"}, term.EXIT_USAGE),
            ("integrated", {"nvidia-580xx-utils"}, term.EXIT_OK),
            ("hybrid", {"mesa"}, term.EXIT_OK),
        ):
            with (
                self.subTest(mode=mode, installed=installed),
                patch.object(pci, "scan_pci", return_value=HYBRID),
                patch.object(
                    pacman, "installed_versions", return_value=installed_list(installed)
                ),
                patch.object(term, "run_shown", return_value=True),
                patch.object(
                    gpu_mode, "apply_mode", return_value=gpu_mode.ModeChange(mode)
                ) as apply_mode,
            ):
                self.assertEqual(gpu_setup.apply_mode(mode, Path("/"), live=True), code)
                self.assertEqual(apply_mode.called, code == term.EXIT_OK)

    def test_rebuild_owed_before_slow_commands(self):
        """Guards: recovery: stopped while systemctl or modprobe runs, only the
        mark says the initramfs is stale."""
        change = gpu_mode.ModeChange(
            "hybrid",
            removed=[gpu_mode.MODE_MODPROBE],
            services=["switcheroo-control.service"],
        )
        with (
            TemporaryDirectory() as t,
            patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
            patch.object(pci, "scan_pci", return_value=HYBRID),
            patch.object(gpu_mode, "apply_mode", return_value=change),
            patch.object(term, "run_shown", side_effect=KeyboardInterrupt),
        ):
            with self.assertRaises(KeyboardInterrupt):
                gpu_setup.apply_mode("hybrid", Path("/"), live=False)
            self.assertTrue(initramfs.REBUILD_OWED.exists())

    def test_full_disk_owes_the_initramfs(self):
        """Guards: recovery: a file may have changed before the one that could
        not be written, and only the mark says the initramfs is stale."""
        full = OSError(28, "No space left on device", "/etc/modprobe.d/x.conf")
        with (
            patch.object(pci, "scan_pci", return_value=HYBRID),
            patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(gpu_mode, "apply_mode", side_effect=full),
            patch.object(gpu_plan, "build_plan", return_value=gpu_plan.GpuPlan()),
            patch.object(gpu_setup, "set_up", side_effect=full),
            patch.object(term, "show_error") as show_error,
        ):
            for name, change in (
                ("mode", lambda: gpu_setup.apply_mode("nvidia", Path("/"), live=False)),
                ("configure", lambda: gpu_setup.configure(load=False)),
            ):
                with (
                    self.subTest(name),
                    TemporaryDirectory() as t,
                    patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
                ):
                    self.assertEqual(change(), term.EXIT_FAILED)
                    self.assertTrue(initramfs.REBUILD_OWED.exists())
                    self.assertIn("No space left", show_error.call_args.args[0])


class TestConfigure(unittest.TestCase):
    def _configure(self, installed, plan=None):
        plan = plan or gpu_plan.GpuPlan(services=["switcheroo-control.service"])
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list(installed),
            ),
            patch.object(pci, "scan_pci", return_value=HYBRID),
            patch.object(gpu_plan, "build_plan", return_value=plan) as build,
            patch.object(gpu_setup, "set_up") as set_up,
            patch.object(gpu_setup, "clean_up_nvidia") as clean_up,
            patch.object(gpu_setup, "_enable_services") as services,
            patch.object(term, "show"),
        ):
            code = gpu_setup.configure()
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

    def test_configure_keeps_a_dropped_branch_in_use(self):
        for module, cleaned in (("linux612-nvidia-470xx", 0), ("mesa", 1)):
            with self.subTest(module=module):
                _code, _build, set_up, clean_up, _services = self._configure(
                    {"nvidia-470xx-utils", module}
                )
                set_up.assert_not_called()
                self.assertEqual(clean_up.call_count, cleaned)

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

    def test_configure_without_the_card_leaves_nvidia(self):
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(pci, "scan_pci", return_value=[INTEL, BROADCOM]),
            patch.object(
                kernel_packages, "installed_kernels", return_value=["linux-big"]
            ),
            patch.object(running_system, "detect_virtualization", return_value="kvm"),
            patch.object(gpu_setup, "set_up") as set_up,
            patch.object(gpu_setup, "clean_up_nvidia") as clean_up,
            patch.object(gpu_setup, "_load_modules") as load,
            patch.object(gpu_setup, "_enable_services") as services,
        ):
            self.assertEqual(gpu_setup.configure(), 0)
        set_up.assert_not_called()
        clean_up.assert_not_called()
        # The rest of the computer is set up all the same.
        self.assertIn(["modprobe", "wl"], load.call_args.args[0])
        self.assertIn("qemu-guest-agent.service", services.call_args.args[0])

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


class TestGuestServices(unittest.TestCase):
    def test_services_follow_the_virtual_machine(self):
        for kind, units in (
            ("vmware", ["vmtoolsd.service"]),
            ("kvm", ["qemu-guest-agent.service", "spice-vdagentd.socket"]),
            ("microsoft", []),
            (None, []),
        ):
            with (
                self.subTest(kind),
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(running_system, "detect_virtualization", lambda k=kind: k),
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                self.assertEqual(gpu_setup.enable_guest_services(), 0)
                self.assertEqual([c.args[0][-1] for c in run.call_args_list], units)


class TestCleanUp(unittest.TestCase):
    def test_clean_up_removes_nvidia_files(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            with_display_managers(root, "lightdm")
            gpu_mode.apply_mode("nvidia", HYBRID, root)
            system_files.write_files({gpu_plan.NVIDIA_MODULES_LOAD: "nvidia\n"}, root)
            with (
                patch.object(term, "show"),
                patch.object(running_system, "LIVE_MARKER", root / "livefs-pkgs.txt"),
                patch.object(term, "run_shown") as run,
                patch.object(term, "show_note") as note,
                patch.object(gpu_fallback, "clear_persisted", return_value=[]),
            ):
                self.assertTrue(gpu_setup.clean_up_nvidia(root, {"mesa"}))
            self.assertFalse((root / gpu_plan.NVIDIA_MODULES_LOAD).exists())
            self.assertIsNone(gpu_mode.read_mode(root))
        # Another root's initramfs (a rescue system's --root): mkinitcpio here
        # would rebuild the running system's, so the caller is told instead.
        run.assert_not_called()
        self.assertIn(str(root), note.call_args.args[0])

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
                    gpu_setup.clean_up_nvidia(root, {"mesa"})
                    removed_inside = not (inside / conf).exists()
                    written = system_files.write_files(
                        {gpu_plan.NVIDIA_MODULES_LOAD: "x\n"}, root
                    )
                with self.subTest(kind):
                    self.assertEqual((Path(host) / conf).read_text(), "nvidia\n")
                    self.assertEqual(removed_inside, kind == "inside")
                    self.assertTrue(written[0].is_relative_to(root))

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
            (
                "etc/modules-load.d/mhwd-gpu.conf",
                "# módulos\r\n \nnvidia\nnvidia-drm\n",
            ),
            ("etc/X11/mhwd.d/nvidia.conf", 'Section "Device"\n'),
            # The hybrid profiles' own, with bumblebee.
            ("etc/modprobe.d/mhwd-nvidia.conf", "blacklist nouveau\n"),
            ("etc/modprobe.d/mhwd-bbswitch.conf", "options bbswitch load_state=0\n"),
        ):
            (root / relative).parent.mkdir(parents=True, exist_ok=True)
            (root / relative).write_bytes(text.encode("latin-1"))
        link = root / "etc/X11/xorg.conf.d/90-mhwd.conf"
        link.parent.mkdir(parents=True)
        link.symlink_to("/etc/X11/mhwd.d/nvidia.conf")

    def test_clean_up_clears_mhwd_nvidia_settings(self):
        """mhwd's post_remove never runs when pacman removes the packages:
        its blacklist of nouveau and drm would leave no driver at all."""
        for installed, cleared in (
            ({"mesa"}, True),
            # A driver of another origin, whatever its branch.
            ({"nvidia-575xx-utils"}, False),
            # A branch Manjaro dropped, still in use.
            ({"nvidia-470xx-utils", "linux612-nvidia-470xx"}, False),
            ({"nvidia-470xx-utils", "nvidia-470xx-dkms"}, False),
            ({"nvidia-390xx-utils", "linux612-nvidia-390xx"}, False),
            ({"nvidia-390xx-utils", "nvidia-390xx-dkms"}, False),
            # Its module left with a kernel update, which keeps the userspace.
            ({"nvidia-390xx-utils", "linux-big"}, True),
            ({"nvidia-470xx-utils", "linux-big"}, True),
            ({"nvidia-390xx-utils", "mhwd-nvidia-390xx"}, True),
            ({"nvidia-390xx-utils", "opencl-nvidia-390xx"}, True),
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
                    gpu_setup.clean_up_nvidia(root, installed)
                modprobe = (root / "etc/modprobe.d/mhwd-gpu.conf").read_text()
                modules = (root / "etc/modules-load.d/mhwd-gpu.conf").read_bytes()
                gone = [
                    not (root / relative).exists()
                    and not (root / relative).is_symlink()
                    for relative in (
                        "etc/X11/mhwd.d/nvidia.conf",
                        "etc/X11/xorg.conf.d/90-mhwd.conf",
                        "etc/modprobe.d/mhwd-nvidia.conf",
                        "etc/modprobe.d/mhwd-bbswitch.conf",
                        "var/lib/mhwd/local/pci/video-nvidia-470xx",
                    )
                ]
                with self.subTest(installed=sorted(installed)):
                    self.assertEqual(gone, [cleared] * 5)
                    self.assertEqual("nouveau" not in modprobe, cleared)
                    self.assertEqual(b"nvidia" not in modules, cleared)
                    # What mhwd did not write, and its other profile, stay.
                    self.assertIn("options snd_hda_intel power_save=1", modprobe)
                    self.assertIn("# módulos\r\n".encode("latin-1"), modules)
                    self.assertTrue(
                        (root / "var/lib/mhwd/local/pci/video-linux").is_dir()
                    )

    def test_mhwd_link_is_read_inside_the_target(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            self._mhwd_nvidia_root(root)
            conf = root / "etc/modules-load.d/mhwd-gpu.conf"
            conf.rename(root / "etc/bdm-test-modules.conf")
            conf.symlink_to("/etc/bdm-test-modules.conf")
            mhwd_leftovers.clear_nvidia(root, {"mesa"})
            self.assertFalse(conf.is_symlink())
            self.assertNotIn(b"nvidia", conf.read_bytes())


class TestBoot(unittest.TestCase):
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
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(gpu_mode, "apply_mode", return_value=change),
                patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(term, "show"),
                patch.object(term, "run_shown", return_value=True) as run,
            ):
                self.assertEqual(gpu_setup.boot(), 0)
            self.assertTrue(owed.exists())
        self.assertNotIn(["mkinitcpio", "-P"], [c.args[0] for c in run.call_args_list])

    def test_boot_keeps_nvidia_beside_old_card(self):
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
                patch.object(nvidia_modeset, "PARAMETER", Path("/nonexistent")),
                patch.object(gpu_fallback, "settle"),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=table
                ),
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(running_system, "cmdline_args", return_value=["quiet"]),
                patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(gpu_fallback, "fall_back") as fall_back,
            ):
                gpu_setup.boot()
                self.assertEqual(fall_back.called, falls_back)

    def test_boot_checks_driver_unless_integrated(self):
        driverless = [
            INTEL,
            PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=None),
        ]
        for mode, expected in (("hybrid", 1), ("integrated", 0)):
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=driverless),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"nvidia-utils"}),
                ),
                patch.object(gpu_mode, "read_mode", return_value=mode),
                patch.object(gpu_mode, "is_complete", return_value=True),
                patch.object(gpu_fallback, "verify_nvidia") as verify,
            ):
                gpu_setup.boot()
            with self.subTest(mode=mode):
                self.assertEqual(verify.call_count, expected)

    def test_boot_gives_dropped_card_to_nouveau(self):
        """A dropped branch's userspace blacklists nouveau by itself, so a
        card its module does not take has no driver until nouveau is loaded
        by name."""
        card = [PciDevice("0000:01:00.0", "10de", "1082", VGA, driver=None)]
        utils = {"nvidia-390xx-utils"}
        for installed, module, cleared, given, status in (
            (utils, False, ["etc/X11/mhwd.d/nvidia.conf"], 1, 0),
            ({*utils, "linux612-nvidia-390xx"}, False, [], 1, 0),
            ({"nvidia-470xx-utils"}, False, ["etc/X11/mhwd.d/nvidia.conf"], 1, 0),
            (utils, False, OSError("full"), 1, term.EXIT_FAILED),
            ({"nvidia-470xx-utils", "linux612-nvidia-470xx"}, True, [], 1, 0),
            # Bumblebee keeps the card without a driver until it is needed.
            ({*utils, "linux612-nvidia-390xx", "bumblebee"}, True, [], 0, 0),
            ({"mesa"}, False, [], 0, 0),
        ):
            with (
                self.subTest(installed=installed, module=module, cleared=cleared),
                TemporaryDirectory() as t,
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(running_system, "cmdline_args", return_value=[]),
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
                patch.object(pci, "scan_pci", return_value=card),
                patch.object(
                    pacman, "installed_versions", return_value=installed_list(installed)
                ),
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(gpu_setup, "_module_exists", return_value=module),
                patch.object(
                    mhwd_leftovers, "clear_nvidia", side_effect=[cleared]
                ) as clear,
                patch.object(gpu_fallback, "settle"),
                patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(gpu_fallback, "fall_back") as fall_back,
                patch.object(term, "show_error"),
            ):
                self.assertEqual(gpu_setup.boot(), status)
                self.assertEqual(fall_back.call_count, given)
                self.assertEqual(
                    [set(c.args[1]) for c in clear.call_args_list], [installed] * given
                )
                self.assertEqual((Path(t) / "owed").exists(), bool(cleared))

    def test_boot_writes_the_vulkan_setting(self):
        nouveau = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        with TemporaryDirectory() as t:
            env = Path(t) / "nvidia-vulkan.env"
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=[nouveau]),
                patch.object(gpu_mode, "read_mode", return_value=None),
                patch.object(gpu_fallback, "NVIDIA_VULKAN_ENV", env),
                patch.object(gpu_fallback, "NVIDIA_ICD", Path(t)),
            ):
                self.assertEqual(gpu_setup.boot(), 0)
            self.assertTrue(env.exists())

    def test_boot_completes_the_recorded_mode(self):
        for mode, complete, installed, applied in (
            ("integrated", True, {"nvidia-utils"}, []),
            ("integrated", False, {"nvidia-utils"}, ["integrated"]),
            ("nvidia", False, {"nvidia-utils"}, ["nvidia"]),
            ("nvidia", False, {"nvidia-470xx-utils", "nvidia-470xx-dkms"}, ["nvidia"]),
            ("nvidia", False, {"mesa"}, ["hybrid"]),
        ):
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=[INTEL, *ON_NVIDIA]),
                patch.object(
                    pacman, "installed_versions", return_value=installed_list(installed)
                ) as asked,
                patch.object(gpu_mode, "read_mode", return_value=mode),
                patch.object(gpu_mode, "is_complete", return_value=complete),
                patch.object(gpu_fallback, "verify_nvidia"),
                patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(gpu_setup, "apply_mode", return_value=0) as apply_mode,
            ):
                self.assertEqual(gpu_setup.boot(), 0)
            with self.subTest(mode=mode, complete=complete, installed=installed):
                self.assertEqual(
                    [c.args[0] for c in apply_mode.call_args_list], applied
                )
                # Every login waits for this unit.
                self.assertEqual(asked.called, not complete)

    def test_boot_mode_request_honored_only_live(self):
        for live, expected in ((False, []), (True, ["nvidia"])):
            with (
                TemporaryDirectory() as t,
                patch.object(
                    running_system, "LIVE_MARKER", Path(t) if live else Path(t) / "-"
                ),
                patch.object(pci, "scan_pci", return_value=HYBRID),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(gpu_mode, "read_mode", return_value="hybrid"),
                patch.object(
                    running_system, "cmdline_args", return_value=["bdm.gpu=nvidia"]
                ),
                patch.object(gpu_setup, "apply_mode", return_value=0) as apply_mode,
            ):
                gpu_setup.boot()
            with self.subTest(live=live):
                self.assertEqual(
                    [c.args[0] for c in apply_mode.call_args_list], expected
                )

    def test_boot_skips_pacman_without_undriven_nvidia(self):
        for driver in (None, "nvidia", "nouveau"):
            devices = [INTEL]
            if driver:
                devices.append(
                    PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=driver)
                )
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(nvidia_modeset, "PARAMETER", Path("/nonexistent")),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(pacman, "installed_versions") as installed,
                patch.object(gpu_mode, "read_mode", return_value="hybrid"),
            ):
                gpu_setup.boot()
            with self.subTest(driver=driver):
                installed.assert_not_called()


class TestKernelCheck(unittest.TestCase):
    def test_check_names_what_kernel_lacks(self):
        plan = gpu_plan.GpuPlan(
            nvidia=nvidia_branches.NvidiaChoice("current", open_module=True),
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
                    [ADA],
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

    def test_check_wants_older_card_module(self):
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

    def test_check_silent_without_nvidia_driver(self):
        with (
            patch.object(
                pacman,
                "installed_versions",
                return_value=installed_list({"mesa"}),
            ),
            patch.object(gpu_plan, "build_plan") as build,
        ):
            self.assertEqual(gpu_setup.check_kernels(), 0)
        build.assert_not_called()

    def test_check_follows_the_installed_branch(self):
        """The hook warns about the installed driver's modules, not about a
        newer branch the card also takes, and never fails."""
        pascal = PciDevice("0000:01:00.0", "10de", "1c03", VGA)
        broadcom = PciDevice("0000:03:00.0", "14e4", "43b1", 0x028000)
        chips = {
            "28a0": nvidia_branches.NvidiaChip("28a0", "RTX 4060", None, frozenset()),
            "1c03": nvidia_branches.NvidiaChip(
                "1c03", "GTX 1060", "580.xx", frozenset()
            ),
        }
        # gpu install brings what the repositories have, and plans for every card.
        installable = {"no module"}
        modules = {"linux-big-nvidia", "linux-big-nvidia-580xx"}
        repo = {"linux-big-broadcom-wl", "nvidia-utils", *modules}
        current, legacy = {"nvidia-utils"}, {"nvidia-580xx-utils"}
        # Installed, cards -> the package named, or None when nothing is said
        for name, installed, devices, said in (
            ("kept 580xx", legacy | {"linux-big-nvidia-580xx"}, [ADA], None),
            ("no module", legacy, [ADA], "linux-big-nvidia-580xx"),
            ("no wl", current | modules, [ADA, broadcom], None),
            ("no card", current, [INTEL, broadcom], None),
            ("another card", current, [pascal], "GPU"),
            ("pair", current, [ADA, pascal], "linux-big-nvidia"),
            ("no module anywhere", legacy, [pascal], "580xx-dkms"),
            ("pair with modules", current | modules, [ADA, pascal], None),
        ):
            kernel = "linux-big" if "anywhere" not in name else "linux-custom"
            with (
                self.subTest(name),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list(installed),
                ),
                patch.object(pci, "scan_pci", return_value=devices),
                patch.object(
                    kernel_packages, "installed_kernels", return_value=[kernel]
                ),
                patch.object(
                    pacman, "repositories", return_value=repository_list(repo)
                ),
                patch.object(
                    nvidia_branches, "load_supported_gpus", return_value=chips
                ),
                patch.object(term, "show") as printed,
            ):
                self.assertEqual(gpu_setup.check_kernels(), 0)
                text = "\n".join(c.args[0] for c in printed.call_args_list)
                if said is None:
                    self.assertEqual(text, "")
                else:
                    self.assertIn(said, text)
                self.assertEqual("gpu install" in text, name in installable)
