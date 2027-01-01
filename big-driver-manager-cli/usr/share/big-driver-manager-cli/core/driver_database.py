"""The packages of drivers this program knows, read from ``assets``: a folder
for each, holding its description and the devices or files it is for."""

from dataclasses import dataclass, field
from pathlib import Path

ASSETS = Path(__file__).resolve().parent.parent / "assets"
_BUSES = ("pci", "usb", "sdio")


@dataclass(kw_only=True)
class DriverEntry:
    """A package, and what core.driver_matching finds of it on this computer."""

    name: str
    # The kind of device it is for, which is the page that lists it: "wifi"...
    category: str
    description: str
    package: str
    detected: bool = False
    installed: bool = False
    # Missing firmware is found by file: its device stays unnamed.
    detected_device_name: str | None = None
    # None = unknown (not checked yet), False = AUR / not in enabled repos
    in_repo: bool | None = None


@dataclass(kw_only=True)
class DriverModule(DriverEntry):
    """A kernel driver, with the devices it is for by the bus they are on."""

    ids: dict[str, frozenset[str]]
    # The device already works with a driver the kernel has, e.g. "r8152".
    device_driver: str = ""


@dataclass(kw_only=True)
class FirmwareEntry(DriverEntry):
    files: frozenset[str] = frozenset()


@dataclass(kw_only=True)
class PeripheralEntry(DriverEntry):
    """A printer or scanner driver, for some models or for all of a brand."""

    usb_ids: frozenset[str] = frozenset()
    usb_vendors: frozenset[str] = frozenset()


@dataclass
class DriverDatabase:
    modules: list[DriverModule] = field(default_factory=list)
    firmware: list[FirmwareEntry] = field(default_factory=list)
    printers: list[PeripheralEntry] = field(default_factory=list)
    scanners: list[PeripheralEntry] = field(default_factory=list)

    def entries(self) -> list[DriverEntry]:
        return [*self.modules, *self.firmware, *self.printers, *self.scanners]


def read_ids(path: Path) -> frozenset[str]:
    """The ids a file lists, in lowercase: "vendor:device", or only vendors.
    None when a package has no such file."""
    if not path.exists():
        return frozenset()
    return frozenset(path.read_text(encoding="utf-8").split())


def load(assets: Path = ASSETS) -> DriverDatabase:
    return DriverDatabase(
        modules=[
            DriverModule(
                name=folder.name,
                category=_text(folder / "category"),
                description=_text(folder / "description"),
                package=_text(folder / "pkg"),
                ids={bus: read_ids(folder / f"{bus}.ids") for bus in _BUSES},
            )
            for folder in _folders(assets / "device-ids")
        ],
        firmware=[
            FirmwareEntry(
                name=folder.name,
                category=_text(folder / "category"),
                description=_text(folder / "description"),
                package=folder.name,
                files=_firmware_files(folder / folder.name),
            )
            for folder in _folders(assets / "firmware")
        ],
        printers=_peripherals(assets / "printer"),
        scanners=_peripherals(assets / "scanner"),
    )


def _folders(kind: Path) -> list[Path]:
    return sorted(folder for folder in kind.iterdir() if folder.is_dir())


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def _firmware_files(path: Path) -> frozenset[str]:
    """None for a package that is not for one device (mkinitcpio-firmware)."""
    return frozenset(_text(path).splitlines()) if path.exists() else frozenset()


def _peripherals(kind: Path) -> list[PeripheralEntry]:
    return [
        PeripheralEntry(
            name=folder.name,
            category=kind.name,
            description=_text(folder / "description"),
            package=folder.name,
            usb_ids=read_ids(folder / "usb.ids"),
            usb_vendors=read_ids(folder / "usb_vendors.ids"),
        )
        for folder in _folders(kind)
    ]
