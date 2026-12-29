"""The texts of the driver lists: translated descriptions and row popovers."""

import unittest
from unittest.mock import patch

from core import driver_database
from core.driver_database import PeripheralEntry
from page_fakes import make_item
from utils import desc_translate
from utils.tooltip_helper import build_tooltip_body


class TestTranslateDescription(unittest.TestCase):
    def test_the_phrases_are_those_of_the_driver_database(self):
        used = set()
        for entry in driver_database.load().entries():
            found = desc_translate._ANY_PHRASE.findall(entry.description)
            self.assertTrue(found, entry.description)
            used.update(phrase.lower() for phrase in found)
        self.assertEqual(set(desc_translate._BY_LOWERCASE) - used, set())

    def translate(self, text: str) -> str:
        """*text* with every known phrase in brackets."""
        with patch.object(desc_translate, "_", lambda phrase: f"[{phrase}]"):
            return desc_translate.translate_description.__wrapped__(text)

    def test_phrases_are_translated_and_models_kept(self):
        for text, translated in (
            ("", ""),
            ("Some unknown text 12345", "Some unknown text 12345"),
            (
                "PRINTING DRIVER FOR HP LaserJet 1020",
                "[Printing driver for] HP LaserJet 1020",
            ),
        ):
            with self.subTest(text):
                self.assertEqual(self.translate(text), translated)

    def test_a_description_starts_with_a_capital(self):
        with patch.object(desc_translate, "_", str.lower):
            self.assertEqual(
                desc_translate.translate_description.__wrapped__(
                    "Wi-Fi driver for Realtek RTL8821CU"
                ),
                "Wi-fi driver for Realtek RTL8821CU",
            )


class TestTooltip(unittest.TestCase):
    def test_says_what_the_row_leaves_out(self):
        body = build_tooltip_body(
            make_item(
                "rtl8821cu",
                package="rtl8821cu-dkms-git",
                detected=True,
                detected_device_name="Realtek RTL8821CU [802.11ac]",
            ),
            "wifi",
        )
        self.assertIn("rtl8821cu-dkms-git", body)
        self.assertIn("Realtek RTL8821CU [802.11ac]", body)
        self.assertIn("built-in kernel driver", body)

    def test_tells_where_the_package_stands(self):
        for facts, status in (
            ({"detected": True, "installed": True}, "Detected and installed"),
            ({"detected": True}, "not yet installed"),
            ({"installed": True}, "Installed"),
            ({"in_repo": True}, "Available in repository"),
            ({"in_repo": False}, "Built from the AUR"),
        ):
            with self.subTest(facts):
                item = make_item("brlaser", PeripheralEntry, **facts)
                self.assertIn(status, build_tooltip_body(item, "printer"))
