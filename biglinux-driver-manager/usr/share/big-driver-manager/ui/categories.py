"""The kinds of device that have a page of their own."""

from dataclasses import dataclass

from ui.i18n import _


@dataclass(frozen=True)
class Category:
    """``id`` is the category of the driver database. ``advice`` helps the
    person decide whether to install a driver of this kind."""

    id: str
    title: str
    icon: str
    description: str
    advice: str


CATEGORIES = (
    Category(
        "wifi",
        _("Wi-Fi"),
        "network-wireless-symbolic",
        _("Wireless network adapter drivers."),
        _(
            "If your Wi-Fi is already working, the built-in kernel driver "
            "is usually the best option. Install an alternative only if "
            "you have connection problems."
        ),
    ),
    Category(
        "ethernet",
        _("Ethernet"),
        "network-wired-symbolic",
        _("Wired network adapter drivers."),
        _(
            "Wired network adapters almost always work out of the box. "
            "An extra driver is only needed for very new or rare hardware."
        ),
    ),
    Category(
        "bluetooth",
        _("Bluetooth"),
        "bluetooth-symbolic",
        _("Bluetooth adapter drivers."),
        _(
            "Some Bluetooth adapters need extra firmware to work. "
            "If pairing fails, installing the firmware for your adapter "
            "may solve the problem."
        ),
    ),
    Category(
        "dvb",
        _("DVB / TV"),
        "tv-symbolic",
        _("Digital TV tuner firmware."),
        _(
            "Digital TV tuners usually need specific firmware. "
            "Without it the device won't be recognized by the system."
        ),
    ),
    Category(
        "sound",
        _("Audio"),
        "audio-speakers-symbolic",
        _("Audio device firmware."),
        _(
            "Most audio devices work with ALSA built into the kernel. "
            "Extra firmware is only needed for specific USB audio interfaces."
        ),
    ),
    Category(
        "webcam",
        _("Webcam"),
        "camera-web-symbolic",
        _("Webcam drivers and firmware."),
        _(
            "Most webcams work automatically. Extra firmware may improve "
            "image quality or enable additional features."
        ),
    ),
    Category(
        "touchscreen",
        _("Touchscreen"),
        "input-touchpad-symbolic",
        _("Touchscreen device firmware."),
        _(
            "If your touchscreen doesn't respond, installing the matching "
            "firmware usually fixes it."
        ),
    ),
    Category(
        "printer",
        _("Printers"),
        "printer-symbolic",
        _("Printer drivers and support packages."),
        _(
            "Printer drivers let the system communicate with your model. "
            "If the printer was detected on your network or USB, installing "
            "the matching driver is recommended."
        ),
    ),
    Category(
        "printer3d",
        _("3D Printers"),
        "printer-symbolic",
        _("3D printer firmware."),
        _(
            "3D printer firmware enables communication between the slicer "
            "and the printer hardware."
        ),
    ),
    Category(
        "scanner",
        _("Scanners"),
        "scanner-symbolic",
        _("Scanner drivers and SANE backends."),
        _(
            "Scanner drivers (SANE backends) allow scanning applications to "
            "communicate with your scanner model."
        ),
    ),
    Category(
        "other",
        _("Other"),
        "application-x-firmware-symbolic",
        _("Additional drivers and firmware."),
        _("Additional drivers and firmware for specialized hardware."),
    ),
)
