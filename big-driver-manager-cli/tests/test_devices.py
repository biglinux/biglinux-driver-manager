"""The devices sysfs shows, on trees made as the kernel makes them."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import devices
from core.devices import Device, WiredLink


class FakeSys(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.sys = Path(folder.name)

    def write(self, folder: str, **attributes: str) -> Path:
        path = self.sys / folder
        path.mkdir(parents=True, exist_ok=True)
        for name, value in attributes.items():
            (path / name).write_text(f"{value}\n")
        return path

    def bind(self, device: str, driver: str | None) -> None:
        if driver:
            (self.sys / device / "driver").symlink_to(self.write(f"drivers/{driver}"))

    def usb(self, name: str, device_id: str, driver: str | None, **interface) -> None:
        """A device with one interface: a link beside it and one inside it."""
        vendor, product = device_id.split(":")
        device = self.write(f"bus/usb/devices/{name}", idVendor=vendor)
        (device / "idProduct").write_text(f"{product}\n")
        link = f"bus/usb/devices/{name}:1.0"
        (device / f"{name}:1.0").symlink_to(self.write(link, **interface))
        self.bind(link, driver)


class TestScan(FakeSys):
    def test_every_bus_is_read(self):
        self.write(
            "bus/pci/devices/0000:01:00.0",
            vendor="0x10ec",
            device="0x8168",
            **{"class": "0x020000"},
        )
        self.bind("bus/pci/devices/0000:01:00.0", "r8169")
        self.usb("2-2.3", "0bda:8153", "r8152")
        self.write("bus/sdio/devices/mmc1:0001:1", vendor="0x024c", device="0xb723")
        self.assertEqual(
            devices.scan_devices(self.sys),
            [
                Device("pci", "10ec:8168", "r8169", "0000:01:00.0"),
                Device("usb", "0bda:8153", "r8152", "2-2.3"),
                Device("sdio", "024c:b723", "", "mmc1:0001:1"),
            ],
        )

    def test_absent_buses_have_no_devices(self):
        self.assertEqual(devices.scan_devices(self.sys), [])

    def test_a_generic_claim_is_not_a_driver(self):
        for driver in ("usbfs", "usbhid"):
            with self.subTest(driver):
                self.usb(f"1-{driver}", "1234:5678", driver)
        self.assertEqual({d.driver for d in devices.scan_devices(self.sys)}, {""})

    def test_only_a_printer_or_scanner_counts(self):
        both = {"printer", "scanner"}
        table = {
            "keyboard": ("03", "01", "usbhid", "", set()),
            "all-in-one": ("07", "01", "usblp", "", both),
            "flatbed scanner": ("ff", "ff", None, "", {"scanner"}),
            "scanner in use": ("ff", "ff", "usbfs", "", {"scanner"}),
            "modem": ("ff", "ff", "option", "", set()),
            "phone being debugged": ("ff", "42", None, "", set()),
            "phone sharing files": ("ff", "ff", None, "MTP", set()),
        }
        for number, (kind, subclass, driver, label, _expected) in enumerate(
            table.values()
        ):
            self.usb(
                f"1-{number}",
                "413c:2107",
                driver,
                bInterfaceClass=kind,
                bInterfaceSubClass=subclass,
                interface=label,
            )
        found = [set(device.kinds) for device in devices.scan_devices(self.sys)]
        self.assertEqual(
            dict(zip(table, found, strict=True)),
            {name: row[-1] for name, row in table.items()},
        )


class TestWiredLinks(FakeSys):
    def interface(self, name: str, driver: str, **attributes: str) -> None:
        device = f"devices/{name}"
        self.write(device)
        self.bind(device, driver)
        folder = self.write(f"class/net/{name}", type="1", **attributes)
        (folder / "device").symlink_to(self.sys / device)

    def test_link_states(self):
        self.interface("enp0s13f0u2u3", "r8152", carrier="0", speed="-1")
        self.interface("enp3s0", "r8169", carrier="1", speed="1000")
        self.interface("enp4s0", "e1000e")  # down: the kernel refuses the carrier
        self.interface("wlp2s0", "rtw89_8852be", carrier="1")
        self.write("class/net/wlp2s0/wireless")
        self.write("class/net/docker0", type="1", carrier="1")
        self.assertEqual(
            devices.wired_links(self.sys),
            [
                WiredLink("enp0s13f0u2u3", "r8152", False),
                WiredLink("enp3s0", "r8169", True, 1000),
                WiredLink("enp4s0", "e1000e", None),
            ],
        )


class TestCommands(unittest.TestCase):
    def test_missing_firmware_is_named_by_its_file(self):
        log = (
            "[    1.234] r8169 0000:01:00.0: Direct firmware load for "
            "rtl_nic/rtl8125a-3.fw failed with error -2\n"
            "[    2.345] iwlwifi: firmware: failed to load "
            "iwlwifi-QuZ-a0-hr-b0-77.ucode (-2)\n"
        )
        with patch.object(devices, "optional_output", return_value=log):
            self.assertEqual(
                devices.missing_firmware(),
                {
                    "/usr/lib/firmware/rtl_nic/rtl8125a-3.fw",
                    "/usr/lib/firmware/iwlwifi-QuZ-a0-hr-b0-77.ucode",
                },
            )

    def test_usb_name_follows_the_id(self):
        line = (
            "Bus 001 Device 003: ID 0bda:8178 Realtek Semiconductor Corp. RTL8192CU\n"
        )
        device = Device("usb", "0bda:8178")
        for output, name in (
            (line * 2, "Realtek Semiconductor Corp. RTL8192CU"),
            ("Bus 001 Device 003: ID 0bda:8178 \n", ""),
            ("", ""),
        ):
            with (
                self.subTest(output),
                patch.object(devices, "optional_output", return_value=output),
            ):
                devices.device_name.cache_clear()
                self.assertEqual(devices.device_name(device), name)

    def test_a_tool_that_fails_answers_nothing(self):
        with patch("subprocess.run", side_effect=FileNotFoundError("dmesg")):
            self.assertEqual(devices.missing_firmware(), set())
