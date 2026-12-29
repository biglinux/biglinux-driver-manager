"""Writes the hwdb table of the USB devices a listed driver is for.

    PYTHONPATH=<the command line's tree> python device-hwdb.py > 70-big-driver-manager.hwdb

99-big-driver-manager.rules reads the mark this table gives them, so that
plugging in anything else starts nothing.
"""

from core import driver_database


def main() -> None:
    database = driver_database.load()
    ids: set[str] = set()
    for module in database.modules:
        ids |= module.ids["usb"]
    for peripheral in (*database.printers, *database.scanners):
        ids |= peripheral.usb_ids
    for device in sorted(ids):
        vendor, product = device.upper().split(":")
        print(f"usb:v{vendor}p{product}*")
    print(" BIG_DRIVER_MANAGER=1")


if __name__ == "__main__":
    main()
