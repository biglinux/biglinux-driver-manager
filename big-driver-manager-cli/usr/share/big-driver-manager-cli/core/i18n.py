"""Translations for the messages of the core and the command line."""

import gettext
from pathlib import Path

DOMAIN = "big-driver-manager-cli"
LOCALE_DIR = Path(__file__).resolve().parents[2] / "locale"

_ = gettext.translation(DOMAIN, LOCALE_DIR, fallback=True).gettext


def N_(text: str) -> str:
    """Mark *text* for the catalogs; it is translated where it is shown."""
    return text


def use_for_argparse() -> None:
    """argparse translates "usage:", "options" and its errors through the
    global domain: point it at the command line's catalog."""
    gettext.bindtextdomain(DOMAIN, LOCALE_DIR)
    gettext.textdomain(DOMAIN)
