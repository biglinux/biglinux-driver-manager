"""
Driver Installer — installs and removes driver/firmware/peripheral packages.

Every change opens pamac-installer: repository packages directly, AUR
packages with --build, together with the build prerequisites DKMS modules
need.
"""

from collections.abc import Callable, Collection

from core import pacman
from core.base_manager import BaseManager
from core.logging_config import get_logger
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


class DriverInstaller(BaseManager):
    """Install/remove driver packages through Pamac."""

    def install_package(
        self,
        package: str,
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
    ) -> None:
        """Install a driver package: from the repositories, or built from the
        AUR together with what a DKMS module needs to build, in one Pamac
        transaction."""
        _logger.info("Installing package: %s", package)
        if _is_in_repo(package):
            install, build = [package], []
        else:
            _logger.info("Package %s not in repos, building it from the AUR", package)
            install, build = [], [package]
            if "dkms" in package:
                lists = pacman.shared_lists()
                install = missing_dkms_prerequisites(
                    lists.installed(), lists.repositories().packages
                )
        self.run_pamac_installer(
            install,
            build=build,
            status_callback=status_callback,
            output_callback=output_callback,
            complete_callback=complete_callback,
        )

    def remove_package(
        self,
        package: str,
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
    ) -> None:
        """Remove a driver package through Pamac."""
        _logger.info("Removing package: %s", package)
        self.run_pamac_installer(
            remove=[package],
            status_callback=status_callback,
            output_callback=output_callback,
            complete_callback=complete_callback,
        )
