"""core.nvidia_branches: the driver branch each chip takes."""

import unittest
import unittest.mock
from pathlib import Path
from tempfile import TemporaryDirectory

from core import nvidia_branches
from core.nvidia_branches import choose_nvidia
from core.pci import PciDevice
from gpu_fakes import (
    ADA,
    AMPERE_3D,
    AUDIO,
    CHIPS,
    FERMI,
    INTEL,
    KEPLER,
    PASCAL,
    UNKNOWN,
    VGA,
    plan_for,
)


class TestChoice(unittest.TestCase):
    def test_current_chip_takes_the_open_module(self):
        choice = choose_nvidia([ADA], CHIPS)
        self.assertEqual(
            (choice.branch, choice.open_module, choice.runtime_pm),
            ("current", True, True),
        )

    def test_3d_controller_class_counts(self):
        self.assertEqual(choose_nvidia([AMPERE_3D], CHIPS).branch, "current")

    def test_580_legacy_is_proprietary(self):
        choice = choose_nvidia([PASCAL], CHIPS)
        self.assertEqual((choice.branch, choice.open_module), ("580xx", False))

    def test_470_legacy(self):
        self.assertEqual(choose_nvidia([KEPLER], CHIPS).branch, "470xx")

    def test_390_and_older_have_no_driver(self):
        choice = choose_nvidia([FERMI], CHIPS)
        self.assertIsNone(choice.branch)
        self.assertEqual(len(choice.unsupported), 1)

    def test_unknown_chip_gets_current_open(self):
        choice = choose_nvidia([UNKNOWN], CHIPS)
        self.assertEqual((choice.branch, choice.open_module), ("current", True))

    def test_mixed_chips_take_oldest_proprietary(self):
        second = PciDevice("0000:02:00.0", "10de", "28a0", VGA)
        choice = choose_nvidia([PASCAL, second], CHIPS)
        self.assertEqual((choice.branch, choice.open_module), ("580xx", False))

    def test_non_display_nvidia_functions_are_ignored(self):
        self.assertEqual(
            choose_nvidia([ADA, AUDIO], CHIPS).chips, ["RTX 4060 Laptop [10de:28a0]"]
        )

    def test_without_nvidias_table_nothing_is_guessed(self):
        choice = choose_nvidia([PASCAL], {})
        self.assertIsNone(choice.branch)
        self.assertIn("supported-gpus.json missing", choice.unsupported[0])

    def test_chips_without_shared_branch_get_none(self):
        choice = choose_nvidia([ADA, KEPLER], CHIPS)
        self.assertIsNone(choice.branch)
        self.assertEqual(len(choice.unsupported), 2)

    def test_mixed_generations_use_shared_branch(self):
        choice = choose_nvidia([ADA, PASCAL], CHIPS)
        self.assertEqual((choice.branch, choice.compatible), ("580xx", ["580xx"]))


class TestBranches(unittest.TestCase):
    def test_compatible_branches(self):
        self.assertEqual(choose_nvidia([ADA], CHIPS).compatible, ["current", "580xx"])
        self.assertEqual(choose_nvidia([PASCAL], CHIPS).compatible, ["580xx"])
        self.assertEqual(choose_nvidia([KEPLER], CHIPS).compatible, ["470xx"])
        self.assertEqual(choose_nvidia([PASCAL, ADA], CHIPS).compatible, ["580xx"])

    def test_forced_580xx_keeps_open_module(self):
        plan = plan_for([INTEL, ADA], nvidia_branch="580xx")
        self.assertEqual(plan.nvidia.branch, "580xx")
        self.assertIn("linux-big-nvidia-580xx-open", plan.install)
        self.assertIn("nvidia-580xx-utils", plan.install)
        self.assertNotIn("nvidia-utils", plan.install)

    def test_forcing_an_incompatible_branch_is_refused(self):
        with self.assertRaises(ValueError):
            plan_for([PASCAL], nvidia_branch="current")
        with self.assertRaises(ValueError):
            plan_for([INTEL], nvidia_branch="580xx")

    def test_branch_packages_by_kernel_pkgbase(self):
        installed = {
            "nvidia-utils",
            "linux-big-nvidia-open",
            "linux-xanmod-lts-nvidia",
            "linux-firmware-nvidia",
            "linux-big-nvidia-580xx",
        }
        current = nvidia_branches.BRANCHES["current"]
        self.assertEqual(
            nvidia_branches.branch_packages(
                current, installed, ["linux-big", "linux-xanmod-lts"]
            ),
            ["linux-big-nvidia-open", "linux-xanmod-lts-nvidia", "nvidia-utils"],
        )
        self.assertEqual(nvidia_branches.installed_branch(installed), "current")
        self.assertIsNone(nvidia_branches.installed_branch({"mesa"}))

    def test_module_metapackage_leaves_with_its_branch(self):
        installed = {
            "nvidia-utils",
            "linux-big73-nvidia-open",
            "linux-big-lts-nvidia-open",
            "linux-big-lts",
            "linux-lts-nvidia-open-meta",
            "linux-lts-meta",
        }
        names = nvidia_branches.branch_packages(
            nvidia_branches.BRANCHES["current"], installed, ["linux-big73"]
        )
        self.assertEqual(
            names,
            [
                "linux-big-lts-nvidia-open",
                "linux-big73-nvidia-open",
                "linux-lts-nvidia-open-meta",
                "nvidia-utils",
            ],
        )


class TestChipTable(unittest.TestCase):
    def test_supported_gpus_json(self):
        with TemporaryDirectory() as t:
            path = Path(t) / "supported-gpus.json"
            path.write_text(
                '{"chips": ['
                '{"devid": "0x28A0", "name": "A", "features": ["kernelopen", "runtimepm"]},'
                '{"devid": "0x28A0", "subdevid": "0x1", "name": "A variant", "features": []},'
                '{"devid": "0x1C03", "name": "B", "legacybranch": "580.xx", "features": []}'
                "]}"
            )
            chips = nvidia_branches.load_supported_gpus(path)
        self.assertEqual(chips["28a0"].name, "A")  # first entry per device ID
        self.assertEqual(chips["1c03"].legacy_branch, "580.xx")
        self.assertEqual(nvidia_branches.load_supported_gpus(Path("/nonexistent")), {})

    @unittest.skipUnless(
        nvidia_branches.SUPPORTED_GPUS_JSON.exists(),
        "nvidia-driver-assistant not installed",
    )
    def test_real_nvidia_table(self):
        chips = nvidia_branches.load_supported_gpus()
        # GTX 1060 6GB (Pascal) -> 580.xx; GTX 780 (Kepler) -> 470.xx;
        # GTX 560 Ti (Fermi) -> none; RTX 4090 (Ada) -> current open
        self.assertEqual(
            choose_nvidia([PciDevice("x", "10de", "1c03", VGA)], chips).branch, "580xx"
        )
        self.assertEqual(
            choose_nvidia([PciDevice("x", "10de", "1004", VGA)], chips).branch, "470xx"
        )
        self.assertIsNone(
            choose_nvidia([PciDevice("x", "10de", "1082", VGA)], chips).branch
        )
        ada = choose_nvidia([PciDevice("x", "10de", "2684", VGA)], chips)
        self.assertEqual((ada.branch, ada.open_module), ("current", True))
