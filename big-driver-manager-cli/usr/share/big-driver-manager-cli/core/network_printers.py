"""The printers the local network announces, and the packages made for them."""

import re
from dataclasses import dataclass

from core.driver_database import DriverDatabase
from core.logging_config import get_logger
from core.subprocess_env import optional_output

_logger = get_logger("NetworkPrinters")


@dataclass(frozen=True)
class NetworkPrinter:
    manufacturer: str  # "" when it says none
    model: str
    ip: str


_SERVICES = ("_ipp._tcp", "_printer._tcp", "_pdl-datastream._tcp")

# What the packages of a manufacturer have in their names.
_PACKAGE_WORDS: dict[str, list[str]] = {
    "brother": ["brother"],
    "epson": ["epson"],
    "canon": ["canon", "cnijfilter", "scangearmp"],
    "hp": ["hp", "hplip"],
    "samsung": ["samsung"],
    "pantum": ["pantum"],
    "kyocera": ["kyocera"],
    "ricoh": ["ricoh"],
    "xerox": ["xerox"],
    "lexmark": ["lexmark"],
    "konica": ["konica"],
    "dell": ["dell"],
    "oki": ["oki"],
    "sharp": ["sharp"],
    "toshiba": ["toshiba"],
    "fuji": ["fuji"],
    "develop": ["develop"],
}


def _manufacturer_key(text: str, prefix: bool = False) -> str:
    """The table's key for a manufacturer as printers announce it ("KONICA
    MINOLTA", "FUJI XEROX", "Hewlett-Packard"), or "" for one it lacks.
    ``prefix`` also takes a first word that only starts with a key, for a
    printer's own name ("Canon_MF640"); never for an announced manufacturer,
    where HPRT is not HP."""
    words = re.split(r"[\s-]+", text.strip().lower())
    if words[0] == "hewlett":
        return "hp"
    if not prefix:
        return words[0] if words[0] in _PACKAGE_WORDS else ""
    return next(
        (key for key in _PACKAGE_WORDS if re.match(rf"{key}(?![a-z])", words[0])),
        "",
    )


def detect_network_printers() -> list[NetworkPrinter]:
    """Ask Avahi: call it off the main loop. A printer announces each protocol
    it speaks; it counts once, by the first answer that says its model."""
    printers: dict[str, NetworkPrinter] = {}
    for service in _SERVICES:
        output = optional_output(["avahi-browse", "-t", "-r", "-p", service])
        for printer in _parse_avahi_output(output):
            known = printers.get(printer.ip)
            if known is None or (not known.model and printer.model):
                printers[printer.ip] = printer
    _logger.info("Printers on the network: %d", len(printers))
    return list(printers.values())


_AVAHI_ESCAPE_RE = re.compile(rb"\\(?:([01]\d\d|2[0-4]\d|25[0-5])|(.))", re.DOTALL)
# Control characters, line separators and bidirectional controls. Joiners stay:
# Persian and Indic text needs them.
_LABEL_BREAKING_RE = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]"
)


def _decode_avahi_escapes(text: str) -> str:
    """Decode avahi-browse escapes: ``\\NNN`` is one byte of UTF-8, in decimal,
    and ``\\c`` the character itself. The text comes from the network and ends in
    labels: what breaks a line or reorders it is dropped."""
    raw = _AVAHI_ESCAPE_RE.sub(
        lambda m: bytes([int(m[1])]) if m[1] else m[2], text.encode()
    )
    return _LABEL_BREAKING_RE.sub("", raw.decode(errors="replace"))


def _parse_avahi_output(output: str) -> list[NetworkPrinter]:
    """The printers in the output of ``avahi-browse -r -p``, whose resolved lines are
    ``=;iface;protocol;name;type;domain;hostname;address;port;txt``."""
    printers: list[NetworkPrinter] = []
    for line in output.splitlines():
        # avahi escapes a semicolon everywhere but in the TXT records, the last field.
        fields = line.split(";", 9)
        if fields[0] != "=" or len(fields) < 10:
            continue
        records = {}
        for record in re.findall(r'"((?:[^"\\]|\\.)*)"', fields[9]):
            key, _equals, value = _decode_avahi_escapes(record).partition("=")
            records[key.strip().lower()] = value.strip()

        announced = records.get("usb_mfg", "")
        name = _decode_avahi_escapes(fields[3])
        manufacturer = _manufacturer_key(announced).capitalize() or announced
        if not manufacturer:
            manufacturer = _manufacturer_key(name, prefix=True).capitalize()
        # product=(Model Name)
        product = re.fullmatch(r"\((.*)\)", records.get("product", ""))
        model = (
            records.get("usb_mdl")
            or records.get("ty")
            or (product[1] if product else "")
        )
        printers.append(NetworkPrinter(manufacturer, model, fields[7]))
    return printers


def _names_manufacturer(package: str, manufacturer: str) -> bool:
    """Whether a package name is for a manufacturer, both in lowercase. One the
    table lacks is whatever the network announced, so only a whole word counts."""
    keywords = _PACKAGE_WORDS.get(manufacturer)
    if keywords:
        return any(keyword in package for keyword in keywords)
    return manufacturer in re.split(r"[-_]", package)


def _names_model(package: str, model: str) -> bool:
    """Whether a package name, in lowercase, holds the number of a model:
    "brother-hl1210w" for "HL-1210W series"."""
    name = re.sub(r"[^a-z0-9]", "", package)
    numbers = [
        number
        for word in model.lower().split()
        if len(number := re.sub(r"[^a-z0-9]", "", word)) > 2
        and re.search(r"\d", number)
    ]
    return any(re.search(rf"(?<!\d){number}(?!\d)", name) for number in numbers)


def match_network_printers(
    database: DriverDatabase, found: list[NetworkPrinter]
) -> int:
    """Mark the packages made for the brand of a printer *found*, naming it in
    those made for its model. Returns how many were not detected before."""
    # No manufacturer is no match.
    announced = [
        (printer.manufacturer.lower(), printer)
        for printer in found
        if printer.manufacturer
    ]
    count = 0
    for entry in database.printers:
        if entry.detected:
            continue
        package = entry.package.lower()
        same_brand = [
            printer
            for manufacturer, printer in announced
            if _names_manufacturer(package, manufacturer)
        ]
        if not same_brand:
            continue
        entry.detected = True
        count += 1
        for printer in same_brand:
            if _names_model(package, printer.model):
                entry.detected_device_name = f"{printer.model} ({printer.ip})"
                break
    return count
