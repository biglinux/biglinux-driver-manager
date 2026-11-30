"""
Driver Installer — installs and removes driver/firmware/peripheral packages.

Every change opens pamac-installer: repository packages directly, AUR
packages with --build, together with the build prerequisites DKMS modules
need.
"""

from collections.abc import Callable

from core.base_manager import BaseManager
from core.hardware_detect import fetch_installed_set
from core.logging_config import get_logger
from core.package_manager import fetch_repo_package_set

_logger = get_logger("DriverInstaller")

# Packages every DKMS build needs besides the headers of each kernel
_DKMS_BUILD_DEPS = ("dkms", "base-devel")


def _is_in_repo(package: str) -> bool:
    """Check if a package is available in the enabled pacman repositories.

    An empty list means pacman could not be read: the name goes to Pamac as
    an install target, which it resolves and shows before anything changes,
    rather than to an AUR build this side would have chosen blind.
    """
    repo = fetch_repo_package_set()
    return not repo or package in repo


def missing_dkms_prerequisites(installed: set[str], available: set[str]) -> list[str]:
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
                install = missing_dkms_prerequisites(
                    fetch_installed_set(), fetch_repo_package_set()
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
