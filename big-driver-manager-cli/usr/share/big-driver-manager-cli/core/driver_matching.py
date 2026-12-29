"""What this computer says of each package of the driver database."""

import functools
from collections.abc import Callable, Collection

from core.devices import Device, device_name
from core.driver_database import DriverDatabase, PeripheralEntry


def mark_entries(
    database: DriverDatabase,
    devices: list[Device],
    missing_firmware: set[str],
    installed: Collection[str],
    offered: Collection[str] | None,
) -> None:
    """*installed* and *offered* name the system's and the repositories'
    packages, *offered* being None when these were not read whole."""
    for entry in database.entries():
        entry.installed = entry.package in installed
        entry.in_repo = None if offered is None else entry.package in offered

    # Naming a device takes a command, and many packages can be for the same one.
    name = functools.cache(device_name)
    for module in database.modules:
        matched = [d for d in devices if d.id in module.ids[d.bus]]
        if matched:
            # One that works must not hide another that needs the driver.
            device = min(matched, key=lambda d: bool(d.driver))
            module.detected = True
            module.detected_device_name = name(device) or None
            module.device_driver = device.driver
    for firmware in database.firmware:
        firmware.detected = not missing_firmware.isdisjoint(firmware.files)
    _mark_peripherals(database.printers, "printer", devices, name)
    _mark_peripherals(database.scanners, "scanner", devices, name)


def _mark_peripherals(
    entries: list[PeripheralEntry],
    kind: str,
    devices: list[Device],
    name: Callable[[Device], str],
) -> None:
    usb = [device for device in devices if device.bus == "usb"]
    # A brand alone says nothing: Dell makes keyboards and Samsung makes phones.
    vendors = {device.id.partition(":")[0] for device in usb if kind in device.kinds}
    for entry in entries:
        # Only a match by model names the device: the brand matches hundreds
        # of drivers made for other models.
        model = next((device for device in usb if device.id in entry.usb_ids), None)
        if model is not None:
            entry.detected_device_name = name(model) or model.id
        entry.detected = model is not None or not vendors.isdisjoint(entry.usb_vendors)
