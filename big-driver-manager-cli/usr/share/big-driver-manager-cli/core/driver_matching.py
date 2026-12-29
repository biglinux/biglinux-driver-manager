"""What this computer says of each package of the driver database."""

from collections.abc import Collection
from dataclasses import dataclass

from core.devices import Device, device_name
from core.driver_database import DriverDatabase, DriverEntry, PeripheralEntry


@dataclass(frozen=True)
class Suggestion:
    """The package to offer for what works without a driver yet."""

    # The name the person's choice not to be told again is kept under.
    key: str
    device_name: str
    entry: DriverEntry


def suggestions(
    database: DriverDatabase,
    devices: list[Device],
    missing_firmware: set[str],
    installed: Collection[str],
) -> list[Suggestion]:
    """One package for each device and use: an all-in-one needs its printer's
    and its scanner's. A device is served by any package installed for it, and
    needs none when the kernel drives it."""
    found: dict[tuple[str, str], Suggestion] = {}

    def suggest(device: Device, candidates: list[DriverEntry]) -> None:
        if candidates and not any(entry.package in installed for entry in candidates):
            entry, key = candidates[0], device.id.upper()
            found[key, entry.category] = Suggestion(key, device_name(device), entry)

    for device in devices:
        if not device.driver:
            suggest(
                device, [m for m in database.modules if device.id in m.ids[device.bus]]
            )
        if device.bus == "usb":
            for entries in (database.printers, database.scanners):
                suggest(
                    device, [entry for entry in entries if device.id in entry.usb_ids]
                )
    for firmware in database.firmware:
        if firmware.package not in installed and not missing_firmware.isdisjoint(
            firmware.files
        ):
            key = f"fw:{firmware.package}"
            found[key, firmware.category] = Suggestion(key, "", firmware)
    return list(found.values())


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

    for module in database.modules:
        matched = [d for d in devices if d.id in module.ids[d.bus]]
        if matched:
            # One that works must not hide another that needs the driver.
            device = min(matched, key=lambda d: bool(d.driver))
            module.detected = True
            module.detected_device_name = device_name(device) or None
            module.device_driver = device.driver
    for firmware in database.firmware:
        firmware.detected = not missing_firmware.isdisjoint(firmware.files)
    _mark_peripherals(database.printers, "printer", devices)
    _mark_peripherals(database.scanners, "scanner", devices)


def _mark_peripherals(
    entries: list[PeripheralEntry], kind: str, devices: list[Device]
) -> None:
    usb = [device for device in devices if device.bus == "usb"]
    # A brand alone says nothing: Dell makes keyboards and Samsung makes phones.
    vendors = {device.id.partition(":")[0] for device in usb if kind in device.kinds}
    for entry in entries:
        # Only a match by model names the device: the brand matches hundreds
        # of drivers made for other models.
        model = next((device for device in usb if device.id in entry.usb_ids), None)
        if model is not None:
            entry.detected_device_name = device_name(model) or model.id
        entry.detected = model is not None or not vendors.isdisjoint(entry.usb_vendors)
