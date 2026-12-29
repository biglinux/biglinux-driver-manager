"""The answers of avahi-browse, and the packages found for the printers in them."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import network_printers
from core.driver_database import DriverDatabase, PeripheralEntry
from core.network_printers import (
    NetworkPrinter,
    _decode_avahi_escapes,
    _parse_avahi_output,
    match_network_printers,
)
from core.subprocess_env import optional_output


def packages(*names: str) -> DriverDatabase:
    return DriverDatabase(
        printers=[
            PeripheralEntry(name=name, category="printer", description="", package=name)
            for name in names
        ]
    )


class TestNetworkPrinters(unittest.TestCase):
    def test_a_printer_counts_once_by_the_answer_with_its_model(self):
        answers = {
            "_ipp._tcp": '=;eth0;IPv4;HP;_ipp._tcp;local;h.local;10.0.0.5;631;""\n',
            "_printer._tcp": "=;eth0;IPv4;HP;_printer._tcp;local;h.local;10.0.0.5;515;"
            '"ty=LaserJet 1020"\n',
            "_pdl-datastream._tcp": "",
        }
        with patch.object(
            network_printers, "optional_output", side_effect=lambda c: answers[c[-1]]
        ):
            self.assertEqual(
                network_printers.detect_network_printers(),
                [NetworkPrinter("Hp", "LaserJet 1020", "10.0.0.5")],
            )

    def test_unbranded_printer_names_no_other(self):
        db = packages("brother-hl1210w")
        found = [
            NetworkPrinter("", "LaserJet 9000", "192.168.1.99"),
            NetworkPrinter("Brother", "HL-1210W", "192.168.1.5"),
        ]
        match_network_printers(db, found)
        self.assertEqual(db.printers[0].detected_device_name, "HL-1210W (192.168.1.5)")

    def test_only_the_driver_of_its_model_names_a_network_printer(self):
        db = packages("brother-mfc-l2700dw", "brother-hl1210w", "brother-hll1210")
        found = [
            NetworkPrinter("Brother", "HL-1210W series", "10.0.0.5"),
            NetworkPrinter("Brother", "MFC-L2700DW", "10.0.0.6"),
        ]
        self.assertEqual(match_network_printers(db, found), 3)
        self.assertEqual(
            [p.detected_device_name for p in db.printers],
            ["MFC-L2700DW (10.0.0.6)", "HL-1210W series (10.0.0.5)", None],
        )

    def test_printer_without_manufacturer_detects_nothing(self):
        # "" is in every package name.
        db = packages("brother-x")
        found = [NetworkPrinter("", "", "192.168.1.99")]
        self.assertEqual(match_network_printers(db, found), 0)
        self.assertFalse(db.printers[0].detected)

    def test_unknown_manufacturer_matches_whole_words(self):
        for manufacturer, matched in (
            ("e", []),
            ("er", []),
            ("Savin", ["ppds-savin"]),
            # Brands of the table also reach packages named after their tools.
            ("Hp", ["hplip-plugin"]),
            ("Dell", ["dell2150-cups"]),
            ("Canon", ["cnijfilter2-mg3600"]),
        ):
            database = packages(
                "hplip-plugin", "dell2150-cups", "ppds-savin", "cnijfilter2-mg3600"
            )
            found = [NetworkPrinter(manufacturer, "M", "10.0.0.5")]
            count = match_network_printers(database, found)
            with self.subTest(manufacturer=manufacturer):
                self.assertEqual(
                    [p.package for p in database.printers if p.detected], matched
                )
                self.assertEqual(count, len(matched))

    def test_announced_manufacturers_reach_their_packages(self):
        output = "".join(
            f'=;eth0;IPv4;P{i};_ipp._tcp;local;h{i}.local;10.0.0.{i};631;"usb_MFG={mfg}" "ty=M"\n'
            for i, mfg in enumerate(
                ("Hewlett-Packard", "KONICA MINOLTA", "FUJI XEROX", "Acme", "HPRT")
            )
        )
        printers = _parse_avahi_output(output)
        # HPRT is a brand of its own, not HP.
        self.assertEqual(
            [p.manufacturer for p in printers],
            ["Hp", "Konica", "Fuji", "Acme", "HPRT"],
        )

    def test_printer_name_gives_manufacturer(self):
        output = "".join(
            f'=;eth0;IPv4;{name};_ipp._tcp;local;h{i}.local;10.0.0.{i};631;"ty=M"\n'
            for i, name in enumerate(("Canon_MF640", "HP-LaserJet", "HPRT_N41"))
        )
        printers = _parse_avahi_output(output)
        self.assertEqual([p.manufacturer for p in printers], ["Canon", "Hp", ""])

    def test_escaped_bytes_are_utf8_text(self):
        # Escapes as libavahi-common 0.9 writes them.
        for escaped, text in (
            (
                "Impress\\195\\163o\\032S\\195\\163o\\.Paulo\\\\x\\059q",
                "Impressão São.Paulo\\x;q",
            ),
            ("\\230\\151\\165\\230\\156\\172\\0321_2-3", "日本 1_2-3"),
            ("\\195\\16965", "é65"),
            ("\\\\065", "\\065"),
            ("raw é", "raw é"),
            ("a\\000\\001\\010\\127\\194\\133b", "ab"),
            ("a\\233b", "a\ufffdb"),
            # Line separators and direction overrides go, joiners stay.
            ("a\u2028\u2029\u202e\u2066\u200f\u061cb", "ab"),
            ("\\226\\128\\174x", "x"),
            ("\u0646\u200c\u0645 \u200d", "\u0646\u200c\u0645 \u200d"),
            ("a\\999b\\", "a999b\\"),
        ):
            with self.subTest(escaped=escaped):
                self.assertEqual(_decode_avahi_escapes(escaped), text)

    def test_txt_record_keeps_separators_and_quotes(self):
        output = (
            "=;eth0;IPv4;P;_ipp._tcp;local;h.local;10.0.0.7;631;"
            '"note=2nd floor; left" "usb_MFG=Canon" '
            '"usb_MDL=MF \\"640\\"\\000 \\195\\169"\n'
        )
        (printer,) = _parse_avahi_output(output)
        self.assertEqual(printer.manufacturer, "Canon")
        self.assertEqual(printer.model, 'MF "640" é')

    def test_undecodable_answer_keeps_other_printers(self):
        answer = (
            b'=;eth0;IPv4;A;_ipp._tcp;local;a.local;10.0.0.7;631;"ty=\xe9"\n'
            b'=;eth0;IPv4;B;_ipp._tcp;local;b.local;10.0.0.8;631;"ty=X"\n'
        )
        with TemporaryDirectory() as directory:
            recorded = Path(directory) / "answer"
            recorded.write_bytes(answer)
            output = optional_output(["cat", str(recorded)])
        printers = _parse_avahi_output(output)
        self.assertEqual([p.ip for p in printers], ["10.0.0.7", "10.0.0.8"])

    def test_blank_name_keeps_scanning(self):
        output = (
            '=;eth0;IPv4;\\032;_ipp._tcp;local;h.local;10.0.0.7;631;"ty=X"\n'
            '=;eth0;IPv4;Epson L3150;_ipp._tcp;local;e.local;10.0.0.8;631;"ty=L3150"\n'
        )
        printers = _parse_avahi_output(output)
        self.assertEqual([p.ip for p in printers], ["10.0.0.7", "10.0.0.8"])
