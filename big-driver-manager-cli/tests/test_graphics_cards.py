"""Names are pci.ids device names, as lspci prints them; generations are
Intel's: Sandy Bridge 6, Ivy Bridge and Haswell 7, Skylake to Coffee Lake 9,
Ice Lake 11, Tiger Lake and Arc 12."""

import unittest

from core.graphics_cards import GraphicsCard, intel_generation


class TestGraphicsCards(unittest.TestCase):
    def test_the_product_is_named_without_its_chip(self):
        for vendor, device, name in (
            (
                "nvidia",
                "TU116 [GeForce GTX 1660 Ti]",
                "NVIDIA GeForce GTX 1660 Ti",
            ),
            ("intel", "HD Graphics 620", "Intel HD Graphics 620"),
            ("virtual", "Virtio 1.0 GPU", "Virtio 1.0 GPU"),
        ):
            with self.subTest(device):
                self.assertEqual(GraphicsCard(vendor, device, None).name, name)

    def test_generation_of_an_intel_card(self):
        for name, generation in (
            (
                "2nd Generation Core Processor Family Integrated Graphics Controller",
                6,
            ),
            (
                "Xeon E3-1200/2nd Generation Core Processor Family Integrated Graphics",
                6,
            ),
            ("Xeon E3-1200 v2/3rd Gen Core processor Graphics Controller", 7),
            (
                "Xeon E3-1200 v3/4th Gen Core Processor Integrated Graphics Controller",
                7,
            ),
            ("Haswell-ULT Integrated Graphics Controller", 7),
            ("Crystal Well Integrated Iris Pro Graphics 5200", 7),
            ("Broadwell-DT/H GT3 [Iris Pro Graphics 6200]", 8),
            ("Broadwell-DT GT3 [Iris Pro Graphics P6300]", 8),
            ("Skylake-H GT4 [Iris Pro Graphics P580]", 9),
            ("HD Graphics 620", 9),
            ("Iris Plus Graphics G7", 11),
            ("Alder Lake-P GT2 [Iris Xe Graphics]", 12),
            ("Unknown Graphics Controller", 0),
        ):
            with self.subTest(name):
                self.assertEqual(intel_generation(name), generation)
