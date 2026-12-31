"""core.gpu_plan: the packages, units and files a machine needs."""

import json
import unittest
from pathlib import Path

from core import gpu_plan, nvidia_branches, pci
from core.gpu_plan import build_plan
from core.nvidia_branches import NvidiaChip
from core.pci import PciDevice
from gpu_fakes import (
    ADA,
    AMD,
    AUDIO,
    BROADCOM,
    CHIPS,
    FERMI,
    INTEL,
    KEPLER,
    KERNELS,
    PASCAL,
    VGA,
    plan_for,
    repo,
)

ASPEED = PciDevice("0000:05:00.0", "1a03", "2000", VGA, boot_vga=True)

REPO = {
    "nvidia-utils",
    "nvidia-settings",
    "linux-big-nvidia-open",
    "nvidia-580xx-utils",
    "nvidia-580xx-settings",
    "linux-big-nvidia-580xx",
}


class TestPlan(unittest.TestCase):
    def test_intel_nvidia_laptop(self):
        plan = plan_for([INTEL, ADA, AUDIO])
        self.assertTrue(plan.hybrid)
        self.assertEqual(
            plan.install,
            [
                "nvidia-utils",
                "nvidia-settings",
                "lib32-nvidia-utils",
                "linux-big-nvidia-open",
                "linux618-nvidia-open",
                "nvidia-prime",
                "switcheroo-control",
            ],
        )
        self.assertIn("switcheroo-control.service", plan.services)
        self.assertIn(gpu_plan.NVIDIA_POWER_UDEV, plan.files)
        self.assertIn(gpu_plan.NVIDIA_POWER_MODPROBE, plan.files)
        self.assertIn(gpu_plan.NVIDIA_MODULES_LOAD, plan.files)
        self.assertEqual(plan.unavailable, [])

    def test_new_drivers_loaded_at_once(self):
        self.assertEqual(plan_for([INTEL, ADA]).load, [["modprobe", "nvidia_drm"]])
        self.assertEqual(plan_for([INTEL, ADA], nonfree=False).load, [])
        wl = plan_for([INTEL, BROADCOM]).load
        self.assertEqual(wl[-1], ["modprobe", "wl"])
        self.assertIn(["modprobe", "-r", "b43"], wl)

    def test_amd_pascal_laptop(self):
        plan = plan_for([AMD, PASCAL])
        self.assertTrue(plan.hybrid)
        self.assertIn("linux-big-nvidia-580xx", plan.install)
        self.assertIn("nvidia-580xx-utils", plan.install)
        self.assertNotIn("nvidia-utils", plan.install)

    def test_desktop_nvidia_drives_alone(self):
        plan = plan_for([ADA])
        self.assertFalse(plan.hybrid)
        self.assertNotIn("nvidia-prime", plan.install)
        self.assertNotIn(gpu_plan.NVIDIA_POWER_UDEV, plan.files)
        self.assertIn(gpu_plan.NVIDIA_MODULES_LOAD, plan.files)

    def test_no_runtime_pm_no_power_files(self):
        chips = dict(
            CHIPS, **{"28a0": NvidiaChip("28a0", "x", None, frozenset({"kernelopen"}))}
        )
        plan = plan_for([INTEL, ADA], chips=chips)
        self.assertNotIn(gpu_plan.NVIDIA_POWER_UDEV, plan.files)

    def test_old_card_keeps_nouveau(self):
        for card in (KEPLER, FERMI):
            with self.subTest(card=card.device):
                plan = plan_for([INTEL, card])
                self.assertEqual([p for p in plan.install if "nvidia" in p], [])
                self.assertNotIn(gpu_plan.NVIDIA_MODULES_LOAD, plan.files)
                self.assertTrue(any("nouveau" in note for note in plan.notes))
                # Both cards on free drivers: programs can still choose one.
                self.assertIn("switcheroo-control", plan.install)
                self.assertIn("switcheroo-control.service", plan.services)

    def test_kernel_without_module_uses_dkms(self):
        plan = plan_for([ADA], kernels=["linux-big", "linux72-comm"])
        self.assertIn("linux-big-nvidia-open", plan.install)
        self.assertIn("nvidia-open-dkms", plan.install)
        self.assertNotIn("linux72-comm-nvidia-open", plan.install)
        # linux72-comm-headers is not in this repo: reported, not installed
        self.assertIn("linux72-comm-headers", plan.unavailable)

    def test_xanmod_kernels_get_their_own_modules(self):
        kernels = ["linux-xanmod", "linux-xanmod-lts"]
        offline = repo(
            "linux-xanmod-nvidia-open",
            "linux-xanmod-lts-nvidia-open",
            "linux-xanmod-lts-nvidia-580xx",
        )
        plan = plan_for([INTEL, ADA], kernels=kernels, repo=offline)
        self.assertIn("linux-xanmod-nvidia-open", plan.install)
        self.assertIn("linux-xanmod-lts-nvidia-open", plan.install)
        self.assertNotIn("nvidia-open-dkms", plan.install)
        pascal = plan_for([PASCAL], kernels=["linux-xanmod-lts"], repo=offline)
        self.assertIn("linux-xanmod-lts-nvidia-580xx", pascal.install)

    def test_xanmod_without_module_uses_dkms(self):
        plan = plan_for(
            [ADA], kernels=["linux-xanmod"], repo=repo("linux-xanmod-headers")
        )
        self.assertIn("nvidia-open-dkms", plan.install)
        self.assertIn("linux-xanmod-headers", plan.install)

    def test_free_drivers_install_no_nvidia(self):
        plan = plan_for([INTEL, ADA], nonfree=False)
        self.assertEqual(plan.install, ["switcheroo-control"])
        self.assertEqual(plan.files, {})

    def test_lib32_only_when_multilib_is_enabled(self):
        plan = plan_for([ADA], repo=repo() - {"lib32-nvidia-utils"})
        self.assertNotIn("lib32-nvidia-utils", plan.install)
        self.assertNotIn("lib32-nvidia-utils", plan.unavailable)

    def test_installed_package_outside_repo_counts(self):
        offline = repo() - {"switcheroo-control"}
        plan = plan_for([INTEL, ADA], repo=offline, installed={"switcheroo-control"})
        self.assertNotIn("switcheroo-control", plan.install + plan.unavailable)

    def test_kernel_metapackage_gets_the_module_metapackage(self):
        # linux-big-lts moves to its next series with linux-big-lts-nvidia-open,
        # which brings that series' module in the same update.
        offline = repo("linux-big73-nvidia-open", "linux-big-lts-nvidia-open")
        plan = plan_for(
            [ADA], kernels=["linux-big73"], repo=offline, kernel_metas=["linux-big-lts"]
        )
        self.assertIn("linux-big73-nvidia-open", plan.install)
        self.assertIn("linux-big-lts-nvidia-open", plan.install)
        manjaro = plan_for(
            [ADA],
            kernels=["linux618"],
            repo=repo("linux-nvidia-open-meta"),
            kernel_metas=["linux-meta"],
        )
        self.assertIn("linux-nvidia-open-meta", manjaro.install)
        # Not installed, or the repositories ahead of the installed release.
        without_meta = plan_for([ADA], kernels=["linux-big73"], repo=offline)
        self.assertNotIn("linux-big-lts-nvidia-open", without_meta.install)

    def test_module_metapackage_kept_when_repositories_lead(self):
        offline = repo("linux-big73-nvidia-open", "linux-big-lts-nvidia-open")
        plan = plan_for(
            [ADA],
            kernels=["linux-big73"],
            repo=offline,
            installed={"linux-big73-nvidia-open", "linux-big-lts-nvidia-open"},
        )
        self.assertIn("linux-big-lts-nvidia-open", plan.wanted)
        self.assertNotIn("linux-big-lts-nvidia-open", plan.install)

    def test_broadcom_wl_per_kernel(self):
        plan = plan_for([INTEL, BROADCOM])
        self.assertIn("linux-big-broadcom-wl", plan.install)
        self.assertIn("linux618-broadcom-wl", plan.install)
        self.assertNotIn(
            "broadcom-wl", " ".join(plan_for([INTEL, BROADCOM], nonfree=False).install)
        )

    def test_virtual_machines(self):
        cases = {
            "oracle": (["virtualbox-guest-utils"], ["vboxservice.service"]),
            "vmware": (["open-vm-tools", "xf86-input-vmmouse"], ["vmtoolsd.service"]),
            "kvm": (
                ["qemu-guest-agent", "spice-vdagent"],
                ["qemu-guest-agent.service", "spice-vdagentd.socket"],
            ),
        }
        for virt, (packages, units) in cases.items():
            with self.subTest(virt=virt):
                plan = plan_for(
                    [PciDevice("0000:00:02.0", "1af4", "1050", VGA)],
                    virtualization=virt,
                )
                self.assertEqual(plan.install, packages)
                self.assertEqual(plan.services, units)

    def test_plan_is_serializable(self):
        json.dumps(plan_for([INTEL, ADA]).to_dict())

    def test_server_bmc_vga_is_ignored(self):
        self.assertFalse(pci.is_hybrid([ASPEED, ADA]))
        self.assertFalse(
            build_plan([ASPEED, ADA], ["linux-big"], REPO, chips=CHIPS).hybrid
        )
        self.assertTrue(pci.is_hybrid([INTEL, ADA]))

    def test_lib32_kept_without_multilib(self):
        plan = build_plan(
            [ADA], ["linux-big"], REPO, chips=CHIPS, installed={"lib32-nvidia-utils"}
        )
        self.assertIn("lib32-nvidia-utils", plan.wanted)
        self.assertNotIn("lib32-nvidia-utils", plan.install + plan.unavailable)
        installed = {"nvidia-utils", "lib32-nvidia-utils"}
        self.assertNotIn(
            "lib32-nvidia-utils",
            gpu_plan.packages_to_replace(plan, installed, ["linux-big"]),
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
            ["linux-big-nvidia"],
        )

    def test_dropped_branch_gives_way(self):
        """A newer card in a computer that still has the 470xx driver."""
        dropped = [
            "lib32-nvidia-470xx-utils",
            "linux618-nvidia-470xx",
            "nvidia-470xx-utils",
            "opencl-nvidia-470xx",
        ]
        installed = {*dropped, "nvidia-prime", "mhwd-nvidia-470xx"}
        plan = plan_for([INTEL, ADA], repo=repo("opencl-nvidia"), installed=installed)
        self.assertIn("opencl-nvidia", plan.install)
        self.assertEqual(
            gpu_plan.packages_to_replace(plan, installed, KERNELS), dropped
        )

    def test_opencl_follows_the_branch(self):
        """The NVIDIA library that OpenCL programs use has to match the module."""
        offered = repo(
            "opencl-nvidia",
            "opencl-nvidia-580xx",
            "lib32-opencl-nvidia",
            "lib32-opencl-nvidia-580xx",
        )
        current, legacy = "opencl-nvidia", "opencl-nvidia-580xx"
        # card, installed -> to install, to remove
        for card, installed, install, remove in (
            (PASCAL, {current}, [legacy], [current]),
            (
                PASCAL,
                {current, f"lib32-{current}"},
                [legacy, f"lib32-{legacy}"],
                [f"lib32-{current}", current],
            ),
            (ADA, {legacy}, [current], [legacy]),
            (ADA, {current}, [current], []),
            (ADA, {"mesa"}, [], []),
            # Nothing to put in its place.
            (KEPLER, {current}, [], []),
        ):
            with self.subTest(card=card.device, installed=sorted(installed)):
                plan = plan_for([card], repo=offered, installed=installed)
                self.assertEqual([p for p in plan.install if "opencl" in p], install)
                self.assertEqual(
                    gpu_plan.packages_to_replace(plan, installed, KERNELS),
                    remove,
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

    def test_commands(self):
        self.assertEqual(
            gpu_plan.pacman_install_command(
                ["a"], Path("/opt/mhwd/pacman-mhwd.conf"), Path("/mnt")
            ),
            [
                "pacman",
                "-S",
                "--noconfirm",
                "--needed",
                "--config",
                "/opt/mhwd/pacman-mhwd.conf",
                "--root",
                "/mnt",
                "a",
            ],
        )
        self.assertEqual(
            gpu_plan.enable_units_command(["x.service"]),
            ["systemctl", "enable", "--now", "--no-block", "--no-warn", "x.service"],
        )
        self.assertEqual(
            gpu_plan.enable_units_command(["x.service"], Path("/mnt")),
            ["systemctl", "--root", "/mnt", "enable", "--no-warn", "x.service"],
        )
        self.assertEqual(
            gpu_plan.enable_units_command(["x.service"], Path("/"), live=True),
            ["systemctl", "start", "--no-block", "x.service"],
        )
