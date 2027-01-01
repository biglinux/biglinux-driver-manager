"""core.gpu_fallback: nouveau for a card the NVIDIA driver leaves alone."""

import argparse
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    gpu_fallback,
    gpu_install,
    gpu_plan,
    kernel_packages,
    nvidia_branches,
    nvidia_modeset,
    pacman,
    pci,
    running_system,
    safe_video,
)
from core.pci import PciDevice
from gpu_fakes import ON_NOUVEAU, ON_NVIDIA, VGA
from package_fakes import installed_list


def _leave_fallback_state(root: Path) -> None:
    """The files an earlier nouveau fallback and the safe-video memory leave."""
    for relative in (
        gpu_fallback.PERSIST_MODPROBE,
        gpu_fallback.PERSIST_MODULES_LOAD,
        gpu_fallback.PERSIST_REASON,
        *safe_video.REMEMBERED,
    ):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("earlier\n")


class TestFallback(unittest.TestCase):
    def test_undriven_nvidia_cards_count_as_failed(self):
        cards = [
            PciDevice("a", "10de", "28a0", VGA, driver=None),
            PciDevice("b", "10de", "28a0", VGA, driver="nouveau"),  # waits for reboot
            PciDevice("c", "10de", "28a0", VGA, driver="nvidia"),
            PciDevice("d", "8086", "a7a0", VGA, driver=None),
            PciDevice("e", "10de", "22be", 0x040300, driver=None),  # HDMI audio
            PciDevice("f", "10de", "2182", VGA, driver="nvidia"),  # no DRM device
        ]
        with (
            TemporaryDirectory() as t,
            patch.object(gpu_fallback, "PCI_DEVICES", Path(t, "pci")) as pci_run,
            patch.object(nvidia_modeset, "PARAMETER", Path(t, "modeset")) as modeset,
        ):
            (pci_run / "c" / "drm" / "card1").mkdir(parents=True)
            (pci_run / "f").mkdir()
            # Without modesetting nvidia_drm registers its device even for a
            # GPU that failed to start: the missing card means something only
            # with modesetting on.
            for value, expected in (("Y", ["a", "f"]), ("N", ["a"])):
                modeset.write_text(value + "\n")
                found = gpu_fallback.undriven_nvidia(cards)
                with self.subTest(modeset=value):
                    self.assertEqual([d.slot for d in found], expected)

    def test_nvidia_vulkan_hidden_without_nvidia_card(self):
        on_nvidia = [PciDevice("0000:01:00.0", "10de", "2182", VGA, True, "nvidia")]
        on_nouveau = [PciDevice("0000:01:00.0", "10de", "2182", VGA, True, "nouveau")]
        # devices, NVIDIA ICD installed -> hidden
        for devices, installed, hidden in (
            (on_nouveau, True, True),
            (on_nvidia, True, False),
            (on_nouveau, False, False),
        ):
            with (
                TemporaryDirectory() as t,
                patch.object(gpu_fallback, "NVIDIA_VULKAN_ENV", Path(t, "env")) as env,
                patch.object(gpu_fallback, "NVIDIA_ICD", Path(t, "icd")) as icd,
            ):
                env.write_text("left from an earlier boot\n")
                if installed:
                    icd.touch()
                gpu_fallback.hide_unused_nvidia_vulkan(devices)
                with self.subTest(driver=devices[0].driver, installed=installed):
                    self.assertEqual(env.exists(), hidden)
                    if hidden:
                        self.assertIn(
                            "VK_LOADER_DRIVERS_DISABLE=nvidia_icd.json", env.read_text()
                        )

    def test_fallback_commands(self):
        plain = gpu_fallback.fallback_commands(["quiet"])
        self.assertEqual(plain[0][:2], ["modprobe", "-r"])
        self.assertIn("nvidia", plain[0])
        self.assertEqual(plain[-1], ["modprobe", "nouveau"])
        biglinux = gpu_fallback.fallback_commands(["nouveau.modeset=0"])
        self.assertEqual(
            biglinux[-2:],
            [["modprobe", "-r", "nouveau"], ["modprobe", "nouveau", "modeset=1"]],
        )

    def test_fall_back_records_its_reason(self):
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "cmdline_args", return_value=["quiet"]),
            patch.object(gpu_fallback, "MARKER", Path(t, "nvidia-fallback")),
            patch.object(subprocess, "run") as run,
        ):
            run.return_value.returncode = 0
            self.assertTrue(gpu_fallback.fall_back("GSP failed"))
            self.assertEqual(gpu_fallback.recorded(), "GSP failed")
        self.assertIn(["modprobe", "nouveau"], [c.args[0] for c in run.call_args_list])

    def test_fall_back_refuses_forbidden_nouveau(self):
        with (
            patch.object(
                running_system,
                "cmdline_args",
                return_value=["module_blacklist=nouveau"],
            ),
            patch.object(subprocess, "run") as run,
        ):
            self.assertFalse(gpu_fallback.fall_back("x"))
        run.assert_not_called()

    def test_driver_without_card_falls_back(self):
        driverless = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=None)]
        with (
            patch.object(gpu_fallback, "settle"),
            patch.object(pci, "scan_pci", return_value=driverless),
            patch.object(running_system, "cmdline_args", return_value=["quiet"]),
            patch.object(gpu_fallback, "fall_back") as fall_back,
        ):
            self.assertFalse(gpu_fallback.verify_nvidia("current"))
        self.assertIn("0000:01:00.0", fall_back.call_args.args[0])

    def test_connector_that_left_is_no_screen(self):
        """Unloading a driver takes its connectors while they are read."""
        card = PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")
        with TemporaryDirectory() as t:
            drm = Path(t, card.slot, "drm", "card0")
            (drm / "card0-DP-1" / "status").mkdir(parents=True)
            with patch.object(gpu_fallback, "PCI_DEVICES", Path(t)):
                self.assertFalse(gpu_fallback.has_screen([card]))
                (drm / "card0-HDMI-A-1").mkdir()
                (drm / "card0-HDMI-A-1" / "status").write_text("connected\n")
                self.assertTrue(gpu_fallback.has_screen([card]))

    def test_blacklisted_nvidia_keeps_the_boot(self):
        driverless = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver=None)]
        with (
            patch.object(gpu_fallback, "settle"),
            patch.object(pci, "scan_pci", return_value=driverless),
            patch.object(
                running_system, "cmdline_args", return_value=["module_blacklist=nvidia"]
            ),
            patch.object(gpu_fallback, "fall_back") as fall_back,
        ):
            self.assertTrue(gpu_fallback.verify_nvidia("current"))
        fall_back.assert_not_called()

    def test_nvidia_in_use(self):
        self.assertTrue(gpu_fallback.nvidia_in_use(ON_NVIDIA))
        self.assertFalse(gpu_fallback.nvidia_in_use(ON_NOUVEAU))

    def test_clear_gives_driver_another_chance(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            _leave_fallback_state(root)
            self.assertEqual(gpu_fallback.persisted_reason(root), "earlier")
            self.assertEqual(len(gpu_fallback.clear_persisted(root)), 6)
            self.assertIsNone(gpu_fallback.persisted_reason(root))
            self.assertEqual(gpu_fallback.clear_persisted(root), [])

    def test_reinstalling_nvidia_clears_fallback(self):
        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"],
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
        )
        with TemporaryDirectory() as t:
            root = Path(t)
            for relative in ("etc", "usr", "usr/bin", "usr/lib"):
                (root / relative).mkdir(parents=True, exist_ok=True)
            _leave_fallback_state(root)
            args = argparse.Namespace(root=root, pmconfig=None)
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
            self.assertIsNone(gpu_fallback.persisted_reason(root))
