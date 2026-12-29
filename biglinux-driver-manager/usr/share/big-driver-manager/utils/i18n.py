"""Translations for the messages of the interface."""

import gettext
from pathlib import Path

LOCALE_DIR = Path(__file__).resolve().parents[2] / "locale"

# One catalog for the process: gettext.gettext looks the catalog up again on
# every call, a cost that long lists such as the printers pay per row.
_translation = gettext.translation("biglinux-driver-manager", LOCALE_DIR, fallback=True)
_ = _translation.gettext
ngettext = _translation.ngettext
pgettext = _translation.pgettext
