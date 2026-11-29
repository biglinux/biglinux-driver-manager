"""
Big Driver Manager - Mesa Manager

This module provides functionality for managing Mesa drivers
including listing, installing, and switching between different versions.

Switching variants asks Pamac to install the variant's packages and nothing
else: Pamac finds what they replace, shows it and asks before anything
changes. This program never asks for a removal, which in cascade would take
the whole desktop with ``mesa``.
"""

import json
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from core.base_manager import BaseManager
from core.hardware_detect import fetch_installed_set
from core.logging_config import get_logger
from core.package_manager import PackageManager
from core.subprocess_env import subprocess_env

_logger = get_logger("MesaManager")


def _load_mesa_drivers() -> list[dict]:
    """Load Mesa driver definitions from external JSON data file.

    Failure to load leaves the Mesa page empty rather than crashing the
    whole app at import time — users can still manage kernels and other
    drivers while the JSON is inspected/repaired.
    """
    data_path = Path(__file__).resolve().parent.parent / "assets" / "mesa_drivers.json"
    try:
        with open(data_path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        _logger.error("mesa_drivers.json not found at %s", data_path)
    except (OSError, json.JSONDecodeError) as exc:
        _logger.error("Failed to load mesa_drivers.json: %s", exc)
    return []


MESA_DRIVERS: list[dict] = _load_mesa_drivers()


def _is_lib32(package: str) -> bool:
    return package.startswith("lib32-")


@dataclass
class MesaSwitchPlan:
    """The packages switching to a Mesa variant hands to Pamac.

    ``install``: the variant's packages. ``skipped``: its 32-bit packages
    the repositories lack on a system without 32-bit Mesa, which has
    nothing to keep in step.
    """

    driver_id: str
    name: str
    install: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "driver": self.driver_id,
            "name": self.name,
            "install": self.install,
            "skipped": self.skipped,
        }


def plan_mesa_switch(
    driver: dict, installed: set[str], available: set[str]
) -> MesaSwitchPlan:
    """Pure planning step of a Mesa variant switch (see ``MesaSwitchPlan``).

    Args:
        driver: entry of ``mesa_drivers.json``.
        installed: names of the installed packages (``pacman -Qq``).
        available: the driver's packages found in the repositories.
    """
    plan = MesaSwitchPlan(
        driver_id=driver.get("id", ""), name=driver.get("name", driver.get("id", ""))
    )
    conflicts = set(driver.get("conflicts") or []) & installed
    has_lib32 = any(_is_lib32(p) for p in installed if p in conflicts or "mesa" in p)
    for package in dict.fromkeys(driver.get("packages") or []):
        if package not in available and _is_lib32(package) and not has_lib32:
            plan.skipped.append(package)
        else:
            plan.install.append(package)
    # Back to Manjaro's mesa: each split package of mesa-big conflicts with
    # Manjaro's namesake, so asking for that brings Pamac to replace it.
    if "mesa" in plan.install:
        for package in sorted(installed):
            namesake = package.removesuffix("-big")
            if (
                package.endswith("-big")
                and namesake not in plan.install
                and not namesake.endswith("mesa")
            ):
                plan.install.append(namesake)
    return plan


class MesaManager(BaseManager):
    """Manager for handling Mesa drivers."""

    def __init__(self, package_manager: PackageManager | None = None) -> None:
        """Initialize the Mesa manager.

        Args:
            package_manager: Optional shared ``PackageManager`` instance.
        """
        super().__init__()
        self._logger = get_logger("MesaManager")
        self.package_manager = package_manager or PackageManager.get_default()
        self.drivers = MESA_DRIVERS.copy()

    def get_available_drivers(
        self, installed_set: set[str] | None = None
    ) -> list[dict]:
        """
        Get a list of available Mesa drivers.

        Args:
            installed_set: Pre-fetched set of installed package names
                (from ``pacman -Qq``). Avoids subprocess calls.

        Returns:
            List of available Mesa drivers with their information.
        """
        active_driver = self._get_active_driver(installed_set)

        drivers = []
        for driver in self.drivers:
            driver_copy = driver.copy()
            driver_copy["active"] = driver_copy["id"] == active_driver
            drivers.append(driver_copy)

        return drivers

    def _get_active_driver(self, installed_set: set[str] | None = None) -> str:
        """
        Determine which Mesa driver is currently active.

        When *installed_set* (from ``pacman -Qq``) is provided, avoids
        per-package ``pacman -Qi`` calls.  ``pacman -Qq`` always returns
        real package names, so virtual provides cannot cause false positives.

        Returns:
            ID of the active driver, or "stable" if not determined.
        """
        if installed_set is not None:
            for driver in self.drivers:
                detect_pkg = driver.get("detect_package", driver["packages"][0])
                if detect_pkg in installed_set:
                    return driver["id"]
        else:
            for driver in self.drivers:
                detect_pkg = driver.get("detect_package", driver["packages"][0])
                if self._is_real_package_installed(detect_pkg):
                    return driver["id"]

        return "stable"

    def find_driver(self, driver_id: str) -> dict | None:
        """The ``mesa_drivers.json`` entry with this id."""
        return next((d for d in self.drivers if d.get("id") == driver_id), None)

    def plan_switch(self, driver: dict) -> MesaSwitchPlan:
        """Plan switching to *driver*; read-only, needs no root."""
        targets = list(dict.fromkeys(driver.get("packages") or []))
        return plan_mesa_switch(
            driver, fetch_installed_set(), self._packages_available(targets)
        )

    def _is_real_package_installed(self, package_name: str) -> bool:
        """
        Check if a package is installed by its exact name, not virtual provides.

        pacman -Q resolves virtual provides (e.g. mesa-tkg-stable provides mesa),
        which causes false positives. This method uses pacman -Qi and verifies
        the Name field matches exactly.

        LANG=C is forced so the "Name" field label is always in English,
        regardless of the user's desktop locale.

        Args:
            package_name: Exact package name to check.

        Returns:
            True if the package is installed with that exact name.
        """
        cmd = ["pacman", "-Qi", package_name]
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=subprocess_env()
        )
        if result.returncode != 0:
            return False
        # Verify the Name field matches exactly
        for line in result.stdout.splitlines():
            if line.startswith("Name"):
                actual_name = line.split(":", 1)[1].strip()
                return actual_name == package_name
        return False

    def _packages_available(self, package_names: list[str]) -> set[str]:
        """Return the subset of package names that exist in the repositories.

        Uses a single ``pacman -Si`` invocation for all packages: pacman
        returns a non-zero exit status if any are missing but still prints
        "Name : <pkg>" blocks for every package it DID find, so parsing
        those blocks is reliable.
        """
        if not package_names:
            return set()
        cmd = ["pacman", "-Si", *package_names]
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=subprocess_env()
        )
        found: set[str] = set()
        for line in result.stdout.splitlines():
            if line.startswith("Name") and ":" in line:
                name = line.split(":", 1)[1].strip()
                if name:
                    found.add(name)
        return found
