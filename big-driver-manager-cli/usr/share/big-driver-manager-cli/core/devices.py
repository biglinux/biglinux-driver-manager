"""The devices of this computer as sysfs lists them, with the driver each one
uses, its wired links and the firmware the kernel asked for in vain."""

import functools
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from core import pci
from core.subprocess_env import optional_output

# Not a driver made for the device: usbfs means "claimed by userspace", and
# usbhid takes any input device, a wheel without its force feedback included.
_USB_GENERIC_DRIVERS = frozenset({"usbfs", "usbhid"})
_MISSING_FIRMWARE_RE = re.compile(
    r"firmware: failed to load (\S+)|Direct firmware load for (\S+) failed"
)


@dataclass(frozen=True)
class Device:
    bus: str  # "pci", "usb" or "sdio"
    id: str  # "0bda:8179", in lowercase as sysfs has it
    driver: str = ""
    slot: str = ""
    # What the interfaces of a USB device say it can be: "printer", "scanner".
    kinds: frozenset[str] = frozenset()


@dataclass(frozen=True)
class WiredLink:
    """Link state of a physical wired network interface."""

    interface: str
    driver: str
    carrier: bool | None  # None = interface administratively down
    speed_mbps: int | None = None


def _bound_driver(device: Path) -> str:
    link = device / "driver"
    return link.resolve().name if link.exists() else ""


def _entries(folder: Path) -> list[Path]:
    """Sorted, none on a computer without that bus."""
    return sorted(folder.iterdir()) if folder.is_dir() else []


def scan_devices(sys_root: Path | None = None) -> list[Device]:
    sys_root = sys_root or pci.SYS_ROOT
    return [
        *(
            Device("pci", device.id, device.driver or "", device.slot)
            for device in pci.scan_pci(sys_root)
        ),
        *_usb_devices(sys_root / "bus/usb/devices"),
        *_sdio_devices(sys_root / "bus/sdio/devices"),
    ]


def _usb_devices(bus: Path) -> Iterator[Device]:
    for folder in _entries(bus):
        vendor, product = (
            pci.read_attribute(folder / "idVendor"),
            pci.read_attribute(folder / "idProduct"),
        )
        if not (vendor and product):
            continue  # an interface, or a device unplugged meanwhile
        # The drivers belong to the interfaces: 2-2.3 has 2-2.3:1.0 and so on.
        interfaces = sorted(folder.glob(f"{folder.name}:*"))
        drivers = [_bound_driver(interface) for interface in interfaces]
        kinds = {kind for interface in interfaces for kind in _kinds(interface)}
        yield Device(
            "usb",
            f"{vendor}:{product}",
            next((d for d in drivers if d and d not in _USB_GENERIC_DRIVERS), ""),
            folder.name,
            frozenset(kinds),
        )


def _kinds(interface: Path) -> set[str]:
    """Scanners have no class of their own: an all-in-one shows its printer,
    others a vendor specific interface no kernel driver takes. A phone's
    debugging (subclass 42) and file transfer interfaces look the same."""
    interface_class = pci.read_attribute(interface / "bInterfaceClass")
    if interface_class == "07":
        return {"printer", "scanner"}
    if (
        interface_class == "ff"
        and pci.read_attribute(interface / "bInterfaceSubClass") != "42"
        and pci.read_attribute(interface / "interface") != "MTP"
        and _bound_driver(interface) in {"", *_USB_GENERIC_DRIVERS}
    ):
        return {"scanner"}
    return set()


def _sdio_devices(bus: Path) -> Iterator[Device]:
    for folder in _entries(bus):
        vendor = pci.plain_id(pci.read_attribute(folder / "vendor"))
        product = pci.plain_id(pci.read_attribute(folder / "device"))
        yield Device("sdio", f"{vendor}:{product}", _bound_driver(folder), folder.name)


@functools.cache  # A command for each, and many packages can be for one device.
def device_name(device: Device) -> str:
    """The product, as lspci or lsusb names it; "" for an SDIO device, which
    has no such list."""
    if device.bus == "pci":
        return pci.device_name(device.slot)
    if device.bus == "usb":
        # Bus 001 Device 003: ID 0bda:8178 Realtek Semiconductor Corp. RTL8192CU
        output = optional_output(["lsusb", "-d", device.id])
        return output.partition("\n")[0].partition(device.id)[2].strip()
    return ""


def wired_links(sys_root: Path | None = None) -> list[WiredLink]:
    """Virtual interfaces (lo, docker, veth, bridges) have no ``device`` and
    Wi-Fi ones have a ``wireless`` folder: neither is listed."""
    links: list[WiredLink] = []
    for interface in _entries((sys_root or pci.SYS_ROOT) / "class/net"):
        device = interface / "device"
        if (
            not device.exists()
            or (interface / "wireless").exists()
            or (interface / "phy80211").exists()
            or pci.read_attribute(interface / "type") != "1"  # ARPHRD_ETHER
        ):
            continue
        # The kernel refuses to say the carrier of an interface that is down.
        carrier = {"0": False, "1": True}.get(pci.read_attribute(interface / "carrier"))
        # -1 or an error without a link.
        speed = pci.read_attribute(interface / "speed")
        links.append(
            WiredLink(
                interface.name,
                _bound_driver(device),
                carrier,
                int(speed) if carrier and speed.isdecimal() else None,
            )
        )
    return links


def missing_firmware() -> set[str]:
    """The firmware files the kernel log says were not found. Empty where only
    root reads that log (``kernel.dmesg_restrict``), which BigLinux allows."""
    return {
        f"/usr/lib/firmware/{(found[1] or found[2]).removeprefix('/usr/lib/firmware/')}"
        for found in _MISSING_FIRMWARE_RE.finditer(optional_output(["dmesg"]))
    }
