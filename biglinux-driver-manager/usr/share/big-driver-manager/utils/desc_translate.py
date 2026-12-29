"""Translates the descriptions of the driver database as they are shown.

A description joins a few set phrases with names of brands and models, such as
"Printing driver for Brother DCP-T310": the phrases go through gettext, the
names stay as they are.
"""

import functools
import re

from utils.i18n import N_, _

# Case does not matter. The longest phrase that fits is the one translated.
_PHRASES = (
    N_("Printing driver for"),
    N_("Printer driver for"),
    N_("Driver for the"),
    N_("Driver for"),
    N_("Driver set (printing and scanning) for"),
    N_("LPR and CUPS driver for the"),
    N_("LPR and CUPS driver for"),
    N_("LPR driver and CUPS wrapper for"),
    N_("LPR driver for"),
    N_("CUPS wrapper for"),
    N_("CUPS driver for the"),
    N_("CUPS driver for"),
    N_("CUPS and LPR drivers for the"),
    N_("color multifunction printer"),
    N_("multifunction printer"),
    N_("ink tank multifunction printer"),
    N_("Wi-Fi multifunction printer"),
    N_("color laser printer"),
    N_("laser printer"),
    N_("inkjet printer"),
    N_("inkjet printers"),
    N_("label and receipt printer"),
    N_("label printer"),
    N_("laser printers"),
    N_("(printer communication)"),
    N_("(print system integration)"),
    N_("Wi-Fi driver for"),
    N_("Wired network driver for"),
    N_("Bluetooth driver for"),
    N_("disables xpad and the MT7612U Wi-Fi driver"),
    N_("wireless adapters"),
    N_("USB wireless adapters"),
    N_("USB dual-band wireless adapters"),
    N_("USB tri-band wireless adapters"),
    N_("Firmware for"),
    N_("Bluetooth firmware for"),
    N_("Firmware files for"),
    N_("digital TV (DVB) receivers"),
    N_("digital TV (DVB) tuners"),
    N_("digital TV tuner"),
    N_("wireless networking chips"),
    N_("Wi-Fi chips"),
    N_("wireless cards"),
    N_("network adapters"),
    N_("touchscreen controllers"),
    N_("USB MIDI interfaces"),
    N_("controller chips"),
    N_("SCSI controllers"),
    N_("legacy devices only"),
    N_("stable tested version"),
    N_("Scanner software for"),
    N_("Scanner driver for"),
    N_("SANE scanner driver for"),
    N_("Image Scan! plugin for"),
    N_("Image Scan! frontend for"),
    N_("Data files required by"),
    N_("one-touch scanning"),
    N_("scanner panel button"),
    N_("PPD files for"),
    N_("Administration tool for managing"),
    N_("printers on your network"),
    N_("(proprietary)"),
)
_BY_LOWERCASE = {phrase.lower(): phrase for phrase in _PHRASES}
_ANY_PHRASE = re.compile(
    "|".join(re.escape(p) for p in sorted(_PHRASES, key=len, reverse=True)),
    re.IGNORECASE,
)


@functools.cache
def translate_description(text: str) -> str:
    translated = _ANY_PHRASE.sub(lambda found: _(_BY_LOWERCASE[found[0].lower()]), text)
    return translated[:1].upper() + translated[1:]
