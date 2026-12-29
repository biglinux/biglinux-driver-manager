"""The database as shipped, and what a computer's devices find in it."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import driver_database, driver_matching
from core.devices import Device
from core.driver_database import (
    DriverDatabase,
    DriverModule,
    FirmwareEntry,
    PeripheralEntry,
)


class TestShippedDatabase(unittest.TestCase):
    """An entry nothing can match is never suggested to anyone."""

    PAGES = frozenset(
        {
            *("wifi", "ethernet", "bluetooth", "dvb", "sound", "webcam"),
            *("touchscreen", "printer", "printer3d", "scanner", "other"),
        }
    )

    @classmethod
    def setUpClass(cls):
        cls.database = driver_database.load()

    def test_every_kind_is_shipped(self):
        for entries in vars(self.database).values():
            self.assertTrue(entries)

    def test_every_entry_has_a_page_and_a_one_line_description(self):
        for entry in self.database.entries():
            with self.subTest(entry=entry.name):
                self.assertIn(entry.category, self.PAGES)
                self.assertRegex(entry.description, r"^[^\t\n]+$")
                self.assertRegex(entry.package, r"^\S+$")

    def test_ids_are_written_as_the_kernel_does(self):
        device = "[0-9a-f]{4}:[0-9a-f]{4}"
        for module in self.database.modules:
            ids = [i for on_bus in module.ids.values() for i in on_bus]
            with self.subTest(module=module.name):
                self.assertTrue(ids)
                for device_id in ids:
                    self.assertRegex(device_id, f"^{device}$")
        for entry in [*self.database.printers, *self.database.scanners]:
            with self.subTest(entry=entry.name):
                self.assertTrue(entry.usb_ids or entry.usb_vendors)
                for device_id in entry.usb_ids:
                    self.assertRegex(device_id, f"^{device}$")
                for vendor in entry.usb_vendors:
                    self.assertRegex(vendor, "^[0-9a-f]{4}$")

    def test_every_firmware_lists_files(self):
        for entry in self.database.firmware:
            # Installs the other firmware packages, holds no file.
            if entry.name == "mkinitcpio-firmware":
                continue
            with self.subTest(firmware=entry.name):
                self.assertTrue(entry.files)
                for file in entry.files:
                    self.assertRegex(file, r"^/\S(.*\S)?$")


class TestLoad(unittest.TestCase):
    def test_a_folder_is_a_package(self):
        files = {
            "device-ids/rtl8821cu/category": "wifi\n",
            "device-ids/rtl8821cu/description": "Realtek adapters\n",
            "device-ids/rtl8821cu/pkg": "rtl8821cu-dkms-git\n",
            "device-ids/rtl8821cu/usb.ids": "0bda:c811\n0bda:c820\n",
            "firmware/b43-firmware/category": "wifi\n",
            "firmware/b43-firmware/description": "Broadcom firmware\n",
            "firmware/b43-firmware/b43-firmware": "/usr/lib/firmware/b43/a.fw\n",
            "printer/brlaser/description": "Brother printers\n",
            "printer/brlaser/usb_vendors.ids": "04f9\n",
            "scanner/brscan4/description": "Brother scanners\n",
            "scanner/brscan4/usb.ids": "04f9:0216\n",
        }
        with TemporaryDirectory() as folder:
            for name, text in files.items():
                path = Path(folder) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
            database = driver_database.load(Path(folder))
        self.assertEqual(
            database,
            DriverDatabase(
                modules=[
                    DriverModule(
                        name="rtl8821cu",
                        category="wifi",
                        description="Realtek adapters",
                        package="rtl8821cu-dkms-git",
                        ids={
                            "pci": frozenset(),
                            "usb": frozenset({"0bda:c811", "0bda:c820"}),
                            "sdio": frozenset(),
                        },
                    )
                ],
                firmware=[
                    FirmwareEntry(
                        name="b43-firmware",
                        category="wifi",
                        description="Broadcom firmware",
                        package="b43-firmware",
                        files=frozenset({"/usr/lib/firmware/b43/a.fw"}),
                    )
                ],
                printers=[
                    PeripheralEntry(
                        name="brlaser",
                        category="printer",
                        description="Brother printers",
                        package="brlaser",
                        usb_vendors=frozenset({"04f9"}),
                    )
                ],
                scanners=[
                    PeripheralEntry(
                        name="brscan4",
                        category="scanner",
                        description="Brother scanners",
                        package="brscan4",
                        usb_ids=frozenset({"04f9:0216"}),
                    )
                ],
            ),
        )


def module(name: str, *usb_ids: str) -> DriverModule:
    return DriverModule(
        name=name,
        category="wifi",
        description="",
        package=name,
        ids={"pci": frozenset(), "usb": frozenset(usb_ids), "sdio": frozenset()},
    )


def peripheral(name: str, *, ids=(), vendors=(), category="printer") -> PeripheralEntry:
    return PeripheralEntry(
        name=name,
        category=category,
        description="",
        package=name,
        usb_ids=frozenset(ids),
        usb_vendors=frozenset(vendors),
    )


def firmware(name: str) -> FirmwareEntry:
    return FirmwareEntry(
        name=name,
        category="wifi",
        description="",
        package=name,
        files=frozenset({f"/usr/lib/firmware/{name}.fw"}),
    )


def mark(
    database: DriverDatabase,
    devices=(),
    missing_firmware=frozenset(),
    installed=(),
    offered=None,
):
    with patch.object(driver_matching, "device_name", lambda d: f"name of {d.id}"):
        driver_matching.mark_entries(
            database, list(devices), set(missing_firmware), installed, offered
        )
    return database


class TestMatching(unittest.TestCase):
    def test_installed_and_offered_packages(self):
        for offered, known in (({"a"}, [True, False]), (None, [None, None])):
            with self.subTest(offered=offered):
                database = mark(
                    DriverDatabase(modules=[module("a"), module("b")]),
                    installed={"b"},
                    offered=offered,
                )
                self.assertEqual([m.installed for m in database.modules], [False, True])
                self.assertEqual([m.in_repo for m in database.modules], known)

    def test_a_module_is_found_by_the_ids_of_its_bus(self):
        database = mark(
            DriverDatabase(modules=[module("a", "0bda:8178"), module("b", "0bda:1")]),
            [Device("usb", "0bda:8178"), Device("pci", "0bda:1")],
        )
        found, absent = database.modules
        self.assertTrue(found.detected)
        self.assertEqual(found.detected_device_name, "name of 0bda:8178")
        self.assertEqual(found.device_driver, "")
        self.assertFalse(absent.detected)

    def test_working_device_does_not_hide_one_without_driver(self):
        works = Device("usb", "0bda:8153", "r8152")
        idle = Device("usb", "0bda:8179")
        for present, driver, name in (
            ([works], "r8152", "name of 0bda:8153"),
            ([works, idle], "", "name of 0bda:8179"),
        ):
            with self.subTest(present=present):
                database = mark(
                    DriverDatabase(modules=[module("a", works.id, idle.id)]), present
                )
                [entry] = database.modules
                self.assertEqual(entry.device_driver, driver)
                self.assertEqual(entry.detected_device_name, name)

    def test_firmware_is_found_by_the_file_the_kernel_missed(self):
        database = mark(
            DriverDatabase(firmware=[firmware("a"), firmware("b")]),
            missing_firmware={"/usr/lib/firmware/a.fw"},
        )
        self.assertEqual([f.detected for f in database.firmware], [True, False])

    def test_a_brand_is_suggested_only_for_its_printers(self):
        table = {
            "printer": (frozenset({"printer"}), (True, None), (True, "name of 04f9:2")),
            "label maker": (frozenset(), (False, None), (True, "name of 04f9:2")),
        }
        for name, (kinds, brand, model) in table.items():
            with self.subTest(name):
                database = mark(
                    DriverDatabase(
                        printers=[
                            peripheral("brand", vendors=["04f9"]),
                            peripheral("model", ids=["04f9:2"]),
                        ]
                    ),
                    [Device("usb", "04f9:2", kinds=kinds)],
                )
                self.assertEqual(
                    [(p.detected, p.detected_device_name) for p in database.printers],
                    [brand, model],
                )


class TestSuggestions(unittest.TestCase):
    IDLE = Device("usb", "0bda:c811")
    DATABASE = DriverDatabase(
        modules=[module("exact", "0bda:c811"), module("generic", "0bda:c811")],
        firmware=[firmware("b43")],
        printers=[peripheral("print", ids=["04f9:2"], vendors=["04f9"])],
        scanners=[peripheral("scan", ids=["04f9:2"], category="scanner")],
    )

    def suggested(self, *devices, missing_firmware=(), installed=()):
        with patch.object(driver_matching, "device_name", lambda d: f"name of {d.id}"):
            found = driver_matching.suggestions(
                self.DATABASE, list(devices), set(missing_firmware), installed
            )
        return [(s.key, s.device_name, s.entry.package) for s in found]

    def test_one_package_for_a_device(self):
        # Two of the same adapter need it once.
        self.assertEqual(
            self.suggested(self.IDLE, Device("usb", "0bda:c811", slot="2-1")),
            [("0BDA:C811", "name of 0bda:c811", "exact")],
        )

    def test_none_for_what_works_or_was_served(self):
        for name, device, installed in (
            ("driven by the kernel", Device("usb", "0bda:c811", "rtw88"), ()),
            ("served by another package", self.IDLE, {"generic"}),
            ("on another bus", Device("pci", "0bda:c811"), ()),
            ("of the brand alone", Device("usb", "04f9:3"), ()),
        ):
            with self.subTest(name):
                self.assertEqual(self.suggested(device, installed=installed), [])

    def test_an_all_in_one_needs_a_driver_for_each_use(self):
        # The kernel's usblp drives the printer's port, not the printer.
        device = Device("usb", "04f9:2", "usblp")
        name = "name of 04f9:2"
        self.assertEqual(
            self.suggested(device),
            [("04F9:2", name, "print"), ("04F9:2", name, "scan")],
        )
        self.assertEqual(
            self.suggested(device, installed={"print"}), [("04F9:2", name, "scan")]
        )

    def test_missing_firmware(self):
        missing = {"/usr/lib/firmware/b43.fw"}
        self.assertEqual(
            self.suggested(missing_firmware=missing), [("fw:b43", "", "b43")]
        )
        self.assertEqual(
            self.suggested(missing_firmware=missing, installed={"b43"}), []
        )
