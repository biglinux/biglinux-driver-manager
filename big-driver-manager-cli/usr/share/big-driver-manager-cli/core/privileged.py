"""The privileged boundary between the interface and the system.

Package changes go through Pamac, which authenticates through its own
service. What else needs root runs through ``big-driver-manager-cli``: the
interface asks polkit for one of a few verbs, and the command line accepts
nothing else.

``_PAMAC_FORMS`` describes what the generic ``install`` and ``remove`` verbs
run; ``cli_to_pamac`` turns a verb into Pamac arguments after validating it.
"""

import os
import re
import sys

from core import term
from core.i18n import _

# Another command line only for a development run: root would run whatever
# path a kept environment (sudo -E) names.
CLI_BIN = (os.geteuid() != 0 and os.environ.get("BDM_CLI_BIN")) or (
    "/usr/bin/big-driver-manager-cli"
)
PKEXEC = "pkexec"
PACMAN = "/usr/bin/pacman"
PAMAC = "/usr/bin/pamac"

# Package names as pacman accepts them. A leading "-" or "." is refused so a
# name can never be read as an option.
_PACKAGE_RE = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]*")

# (verb, flags) -> Pamac arguments, run as the caller: Pamac shows the
# transaction and asks. The package names follow. Pamac's remove takes what
# depends on the packages too (the whole desktop for mesa); --unneeded keeps
# pacman -R's refusal.
_PAMAC_FORMS: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {
    ("install", ()): ("install",),
    ("install", ("--reinstall",)): ("reinstall",),
    # The command line's flag decides, not Pamac's preference for orphans.
    ("remove", ()): ("remove", "--unneeded", "--no-orphans"),
    ("remove", ("--recursive",)): ("remove", "--unneeded", "--recursive"),
}

# Live media, as root, where nobody is there to answer: pacman's forms. No
# cascade form (-Rc): with --noconfirm it removes the whole desktop for mesa.
_PACMAN_FORMS: dict[tuple[str, tuple[str, ...]], tuple[str, ...]] = {
    ("install", ()): ("-S", "--noconfirm", "--needed"),
    ("install", ("--reinstall",)): ("-S", "--noconfirm"),
    ("remove", ()): ("-R", "--noconfirm"),
    ("remove", ("--recursive",)): ("-Rns", "--noconfirm"),
}


class PrivilegedRequestError(ValueError):
    """A request outside what the command line accepts."""


def validate_packages(packages: list[str]) -> list[str]:
    if not packages:
        raise PrivilegedRequestError("no packages given")
    for name in packages:
        if not _PACKAGE_RE.fullmatch(name):
            raise PrivilegedRequestError(f"invalid package name: {name!r}")
    return packages


def cli_to_pamac(verb: str, flags: list[str], packages: list[str]) -> list[str]:
    """Pamac arguments for a generic install or remove request."""
    return [*_form(_PAMAC_FORMS, verb, flags), *validate_packages(packages)]


def cli_to_pacman(verb: str, flags: list[str], packages: list[str]) -> list[str]:
    """pacman's command for the same request on live media, as root."""
    return [PACMAN, *_form(_PACMAN_FORMS, verb, flags), *validate_packages(packages)]


def _form(
    forms: dict[tuple[str, tuple[str, ...]], tuple[str, ...]],
    verb: str,
    flags: list[str],
) -> tuple[str, ...]:
    options = forms.get((verb, tuple(flags)))
    if options is None:
        raise PrivilegedRequestError(f"unsupported request: {verb} {' '.join(flags)}")
    return options


def is_root() -> bool:
    return os.geteuid() == 0


def cli_command(args: list[str]) -> list[str]:
    """The command line itself (it validates its arguments): directly when
    already root, through pkexec otherwise."""
    if is_root():
        return [CLI_BIN, *args]
    return [PKEXEC, CLI_BIN, *args]


def elevate(argv: list[str]) -> int:
    """Run the same request as root through pkexec: polkit asks for the
    password in the terminal. Without a terminal there is nobody to ask."""
    if not sys.stdin.isatty():
        term.show_error(
            _("This needs administrator rights: run it with sudo or pkexec.")
        )
        return term.EXIT_NOT_ROOT
    color = "always" if term.enabled() else "never"
    term.show(
        term.step(_("Administrator rights are needed; asking for the password..."))
    )
    try:
        os.execvp(PKEXEC, [PKEXEC, CLI_BIN, f"--color={color}", *argv])
    except OSError as error:
        term.show_error(str(error))
    return term.EXIT_NOT_ROOT


def refuse_root() -> None:
    """Pamac never runs as root: root came through sudo or a kept polkit
    authorization, and Pamac would take its answers from whoever started the
    request."""
    if is_root():
        raise PrivilegedRequestError(
            _(
                "Pamac runs as your own user: run this without sudo or pkexec, and "
                "Pamac asks for the password itself."
            )
        )
