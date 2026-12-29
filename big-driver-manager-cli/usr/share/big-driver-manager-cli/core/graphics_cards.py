"""The graphics cards of this computer, named as people know them."""

import re
from dataclasses import dataclass

from core import pci

_BRANDS = {"nvidia": "NVIDIA", "intel": "Intel", "amd": "AMD"}

# Intel graphics by the processor's code name, which lspci puts first...
_INTEL_CODE_NAMES = {
    6: "sandy ?bridge",
    7: "ivy ?bridge|haswell|crystal well",
    8: "broadwell",
    9: "skylake|(?:kaby|coffee|comet|whiskey|amber|apollo|gemini) ?lake",
    11: "(?:ice|elkhart|jasper) ?lake|lakefield",
    12: "(?:tiger|rocket|alder|raptor|meteor|arrow|lunar|panther|wildcat) ?lake"
    r"|dg[12]\b|battlemage|\barc |\bxe\b",
}
# ...or by its number, when that is all there is: the generation of a card whose
# number is at least the one given.
_INTEL_NUMBERS = (
    (
        r"\b(\d\d?)(?:st|nd|rd|th) gen(?:eration)? core\b",
        ((11, 12), (6, 0), (5, 8), (3, 7), (2, 6)),
    ),
    (r"\buhd graphics (\d+)", ((700, 12), (0, 9))),
    (r"\biris pro(?: graphics)? p?(\d+)", ((6000, 8), (5000, 7), (0, 9))),
    (r"\biris graphics p?(\d+)", ((6000, 8), (5000, 7), (0, 9))),
    (r"\bhd graphics p?(\d+)", ((5300, 8), (4000, 7), (2000, 6), (500, 9))),
    (r"\biris plus (?:graphics )?g?(\d+)", ((600, 9), (0, 11))),
)


@dataclass(frozen=True)
class GraphicsCard:
    vendor: str  # as pci.PciDevice.vendor_name: "nvidia", "intel", "amd"...
    device: str  # lspci's name, the chip and then the product
    driver: str | None  # the kernel driver that has the card

    @property
    def brand(self) -> str:
        """As the maker writes it, "" for a virtual card or a rare maker's."""
        return _BRANDS.get(self.vendor, "")

    @property
    def name(self) -> str:
        """The brand and the product, without the chip: NVIDIA GeForce GTX 1660 Ti."""
        product = re.search(r"\[(.+)\]$", self.device)
        return f"{self.brand} {product[1] if product else self.device}".lstrip()


def graphics_cards() -> list[GraphicsCard]:
    """Runs lspci once for each card."""
    return [
        GraphicsCard(
            device.vendor_name,
            pci.device_name(device.slot) or f"[{device.vendor}:{device.device}]",
            device.driver,
        )
        for device in pci.display_devices(pci.scan_pci())
    ]


def intel_generation(device: str) -> int:
    """The generation of the Intel graphics lspci names *device*.

    6 = Sandy Bridge, 7 = Ivy Bridge / Haswell, 8 = Broadwell,
    9 = Skylake / Kaby Lake / Coffee Lake, 11 = Ice Lake,
    12 = Tiger Lake and newer, Xe and Arc. 0 when unrecognized.
    """
    name = device.lower()
    for generation, code_names in _INTEL_CODE_NAMES.items():
        if re.search(code_names, name):
            return generation
    for pattern, generations in _INTEL_NUMBERS:
        if match := re.search(pattern, name):
            number = int(match[1])
            return next((gen for least, gen in generations if number >= least), 0)
    return 0
