"""Package changes through ``pamac-installer``, Pamac's own window: it reviews
the transaction, asks whatever it needs and applies it as the user's request."""

import os
import re
import shutil
import subprocess
from collections.abc import Sequence

from core.i18n import _
from core.operation import Operation
from core.privileged import PrivilegedRequestError, validate_packages

PAMAC_INSTALLER = "pamac-installer"
# pacman renames an entry here for every package it installs, updates or removes.
_PACMAN_LOCAL_DB = "/var/lib/pacman/local"
# A package file, in a repository or in pacman's cache, as pacman -Sp finds
# it: pamac-installer writes it again even at the version installed.
PACKAGE_FILE_RE = re.compile(r"(?:https?://|/)\S+\.pkg\.tar\.(?:zst|xz)")


def apply(
    operation: Operation,
    *,
    install: Sequence[str] = (),
    remove: Sequence[str] = (),
    build: Sequence[str] = (),
) -> bool:
    """Open the window for one transaction and wait for it. *install* takes
    package names and files, *build* names from the AUR."""
    names = [
        *(p for p in install if not PACKAGE_FILE_RE.fullmatch(p)),
        *remove,
        *build,
    ]
    try:
        if names:
            validate_packages(names)
    except PrivilegedRequestError as error:
        return operation.fail(str(error))
    pamac = shutil.which(PAMAC_INSTALLER)
    if not pamac:
        return operation.fail(
            _("pamac-installer was not found: install the pamac-gtk package.")
        )
    command = [pamac, *install]
    if remove:
        command += ["--remove", *remove]
    if build:
        command += ["--build", *build]
    return _run(operation, command)


def _run(operation: Operation, command: list[str]) -> bool:
    operation.output(_("Command: {}").format(" ".join(command)))
    operation.status(
        _(
            "Continue in the Pamac window: it shows what will change and "
            "asks before changing anything."
        )
    )
    before = os.stat(_PACMAN_LOCAL_DB).st_mtime_ns
    # A window of the user's own session, in the user's language.
    returncode = subprocess.run(
        command, stdin=subprocess.DEVNULL, check=False
    ).returncode
    if returncode == 0:
        return True
    operation.output(
        _("pamac-installer finished with exit code {}.").format(returncode)
    )
    # A driver whose module does not compile stays installed.
    if os.stat(_PACMAN_LOCAL_DB).st_mtime_ns != before:
        return operation.fail(
            _(
                "Pamac installed or removed packages, but a later step "
                "failed: its window told which. What was installed may "
                "not work."
            )
        )
    return operation.fail(
        _(
            "Pamac did not apply the changes: they were canceled in its "
            "window or failed there."
        )
    )
