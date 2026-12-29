"""core.pci: the PCI devices sysfs lists."""

import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core import pci
from core.pci import PciDevice
from gpu_fakes import ADA, THREE_D, VGA


class TestScan(unittest.TestCase):
    def _device(
        self, base: Path, slot, vendor, device, klass, boot_vga=None, driver=None
    ):
        d = base / "bus/pci/devices" / slot
        d.mkdir(parents=True)
        (d / "vendor").write_text(f"0x{vendor}\n")
        (d / "device").write_text(f"0x{device}\n")
        (d / "class").write_text(f"0x{klass:06x}\n")
        if boot_vga is not None:
            (d / "boot_vga").write_text("1\n" if boot_vga else "0\n")
        if driver:
            target = base / "bus/pci/drivers" / driver
            target.mkdir(parents=True, exist_ok=True)
            os.symlink(target, d / "driver")

    def test_scan_pci_reads_sysfs(self):
        with TemporaryDirectory() as t:
            base = Path(t)
            self._device(base, "0000:00:02.0", "8086", "A7A0", VGA, True, "i915")
            self._device(base, "0000:01:00.0", "10DE", "28A0", THREE_D, False, "nvidia")
            self._device(base, "0000:00:1f.3", "8086", "51c8", 0x040380)
            devices = pci.scan_pci(base)
        display = pci.display_devices(devices)
        self.assertEqual([d.vendor_name for d in display], ["intel", "nvidia"])
        self.assertEqual(display[1].device, "28a0")
        self.assertEqual((display[0].boot_vga, display[0].driver), (True, "i915"))
        self.assertIsNone(devices[1].driver if not devices[1].is_display else None)

    def test_vendor_names_never_come_from_strings(self):
        # "NVIDIA Corporation" contains "ati": only the ID decides.
        self.assertEqual(ADA.vendor_name, "nvidia")
        self.assertEqual(PciDevice("x", "1af4", "1050", VGA).vendor_name, "virtual")
