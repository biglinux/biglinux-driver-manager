"""The descriptions of the driver lists, translated."""

import unittest
from unittest.mock import patch

from core import driver_database
from ui import descriptions


class TestTranslateDescription(unittest.TestCase):
    def test_the_phrases_are_those_of_the_driver_database(self):
        used = set()
        for entry in driver_database.load().entries():
            found = descriptions._ANY_PHRASE.findall(entry.description)
            self.assertTrue(found, entry.description)
            used.update(phrase.lower() for phrase in found)
        self.assertEqual(set(descriptions._BY_LOWERCASE) - used, set())

    def translate(self, text: str) -> str:
        """*text* with every known phrase in brackets."""
        with patch.object(descriptions, "_", lambda phrase: f"[{phrase}]"):
            return descriptions.translate_description.__wrapped__(text)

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
        with patch.object(descriptions, "_", str.lower):
            self.assertEqual(
                descriptions.translate_description.__wrapped__(
                    "Wi-Fi driver for Realtek RTL8821CU"
                ),
                "Wi-fi driver for Realtek RTL8821CU",
            )
