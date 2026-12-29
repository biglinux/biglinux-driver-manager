"""Installs a driver package, from the repositories or from the AUR."""

from collections.abc import Collection

from core import pacman, pamac_window
from core.logging_config import get_logger
from core.operation import Operation
from core.subprocess_env import CommandError

_logger = get_logger("DriverInstaller")

# Packages every DKMS build needs besides the headers of each kernel
_DKMS_BUILD_DEPS = ("dkms", "base-devel")


def _is_in_repo(package: str) -> bool:
    """Whether the enabled repositories offer *package*. With one unread the
    name goes to Pamac as an install target, which it resolves and shows before
    anything changes, rather than to an AUR build chosen blind."""
    try:
        offered, errors = pacman.shared_lists().repositories()
    except CommandError as error:
        _logger.warning("%s", error)
        return True
    return package in offered or bool(errors)


def missing_dkms_prerequisites(
    installed: Collection[str], available: Collection[str]
) -> list[str]:
    """Return the repo packages still needed to build a DKMS module.

    Includes dkms, base-devel and the headers of every installed kernel,
    so the module is built for all of them — not only the running one.
    """
    needed = [pkg for pkg in _DKMS_BUILD_DEPS if pkg not in installed]
    for name in sorted(installed):
        headers = f"{name}-headers"
        if (
            name.startswith("linux")
            and not name.endswith("-headers")
            and headers in available
            and headers not in installed
        ):
            needed.append(headers)
    return [pkg for pkg in needed if pkg in available]


def install_package(operation: Operation, package: str) -> bool:
    """*package* from the repositories, or built from the AUR together with
    what a DKMS module needs to build, in one Pamac transaction."""
    if _is_in_repo(package):
        return pamac_window.apply(operation, install=[package])
    _logger.info("%s is not in the repositories: building it from the AUR", package)
    prerequisites = []
    if "dkms" in package:
        lists = pacman.shared_lists()
        prerequisites = missing_dkms_prerequisites(
            lists.installed(), lists.repositories().packages
        )
    return pamac_window.apply(operation, install=prerequisites, build=[package])
