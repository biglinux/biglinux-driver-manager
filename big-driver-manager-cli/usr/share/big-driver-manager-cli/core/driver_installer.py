"""Installs a driver package, from the repositories or from the AUR."""

from collections.abc import Collection

from core import pacman, pamac_window
from core.logging_config import get_logger
from core.operation import Operation
from core.subprocess_env import CommandError

_logger = get_logger("DriverInstaller")

# What building a DKMS package from the AUR needs besides the kernel headers.
_AUR_DKMS_NEEDS = ("dkms", "base-devel")


def _missing_headers(installed: Collection[str], offered: Collection[str]) -> list[str]:
    """The headers of every kernel, which a DKMS module is built against and no
    package depends on: the next boot may be of another one."""
    headers = [
        f"{name}-headers"
        for name in sorted(installed)
        if name.startswith("linux") and not name.endswith("-headers")
    ]
    return [name for name in headers if name in offered and name not in installed]


def install_package(operation: Operation, package: str) -> bool:
    """*package* from the repositories, or built from the AUR, together with
    what a DKMS module needs to build, in one Pamac transaction."""
    lists = pacman.shared_lists()
    try:
        offered, errors = lists.repositories()
    except CommandError as error:
        _logger.warning("%s", error)
        offered, errors = {}, [str(error)]
    # With a repository unread the name goes to Pamac as an install target,
    # which it resolves and shows before anything changes, rather than to an
    # AUR build chosen blind.
    from_aur = package not in offered and not errors
    needed: list[str] = []
    if "dkms" in package:
        installed = lists.installed()
        needed = _missing_headers(installed, offered)
        if from_aur:
            needed += [
                name
                for name in _AUR_DKMS_NEEDS
                if name in offered and name not in installed
            ]
    if not from_aur:
        return pamac_window.apply(operation, install=[*needed, package])
    _logger.info("%s is not in the repositories: building it from the AUR", package)
    return pamac_window.apply(operation, install=needed, build=[package])
