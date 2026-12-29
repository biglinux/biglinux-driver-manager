"""The PCI devices of this computer, read from sysfs and told apart by vendor
id, never by the names lspci prints."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from core import running_system
from core.subprocess_env import optional_output

VENDOR_NVIDIA = "10de"
VENDOR_INTEL = "8086"
VENDOR_AMD = "1002"
_VENDOR_NAMES = {VENDOR_NVIDIA: "nvidia", VENDOR_INTEL: "intel", VENDOR_AMD: "amd"}

# Virtual GPUs: QEMU/virtio, Red Hat QXL, VirtualBox, VMware, Cirrus
_VIRTUAL_VENDORS = frozenset({"1af4", "1b36", "80ee", "15ad", "1013"})


@dataclass(frozen=True)
class PciDevice:
    slot: str
    vendor: str  # lowercase hex, no 0x
    device: str
    pci_class: int
    boot_vga: bool = False
    driver: str | None = None

    @property
    def id(self) -> str:
        return f"{self.vendor}:{self.device}"

    @property
    def is_display(self) -> bool:
        return self.pci_class >> 16 == 0x03

    @property
    def vendor_name(self) -> str:
        if self.vendor in _VENDOR_NAMES:
            return _VENDOR_NAMES[self.vendor]
        return "virtual" if self.vendor in _VIRTUAL_VENDORS else "other"


def read_attribute(path: Path) -> str:
    """A sysfs file, "" when it is missing or the device has just gone."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def bound_driver(device: Path) -> str:
    """The driver holding a device, "" when none does or it has just let go."""
    try:
        return os.path.basename(os.readlink(device / "driver"))
    except OSError:
        return ""


def plain_id(value: str) -> str:
    return value.lower().removeprefix("0x")


SYS_ROOT = running_system.overridable("BDM_SYS_ROOT", "/sys")


def scan_pci(sys_root: Path | None = None) -> list[PciDevice]:
    sys_root = sys_root or SYS_ROOT
    devices = []
    base = sys_root / "bus" / "pci" / "devices"
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return devices
    for entry in entries:
        try:
            pci_class = int(read_attribute(entry / "class") or "0", 16)
        except ValueError:
            continue
        devices.append(
            PciDevice(
                slot=entry.name,
                vendor=plain_id(read_attribute(entry / "vendor")),
                device=plain_id(read_attribute(entry / "device")),
                pci_class=pci_class,
                boot_vga=read_attribute(entry / "boot_vga") == "1",
                driver=bound_driver(entry) or None,
            )
        )
    return devices


def display_devices(devices: list[PciDevice]) -> list[PciDevice]:
    return [d for d in devices if d.is_display]


def nvidia_gpus(devices: list[PciDevice]) -> list[PciDevice]:
    return [d for d in display_devices(devices) if d.vendor == VENDOR_NVIDIA]


def device_name(slot: str) -> str:
    """The card's marketing name from lspci, or "" when lspci cannot tell."""
    output = optional_output(["lspci", "-mm", "-s", slot])
    fields = output.split('"')
    # Slot "Class" "Vendor" "Device" ...: the quoted fields are 1, 3, 5
    return fields[5].strip() if len(fields) > 5 else ""


def is_hybrid(devices: list[PciDevice]) -> bool:
    """An NVIDIA GPU next to an Intel or AMD one; a server's BMC VGA (ASPEED,
    Matrox) is no second GPU to switch to."""
    vendors = {d.vendor for d in display_devices(devices)}
    return VENDOR_NVIDIA in vendors and bool(vendors & {VENDOR_INTEL, VENDOR_AMD})
