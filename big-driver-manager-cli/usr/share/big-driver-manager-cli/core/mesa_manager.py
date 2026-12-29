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
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from core import pacman
from core.base_manager import BaseManager
from core.logging_config import get_logger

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
    driver: dict, installed: Collection[str], available: Collection[str]
) -> MesaSwitchPlan:
    """Pure planning step of a Mesa variant switch (see ``MesaSwitchPlan``).

    Args:
        driver: entry of ``mesa_drivers.json``.
        installed: names of the installed packages.
        available: names of the packages the repositories offer.
    """
    plan = MesaSwitchPlan(
        driver_id=driver.get("id", ""), name=driver.get("name", driver.get("id", ""))
    )
    conflicts = set(driver.get("conflicts") or []).intersection(installed)
    has_lib32 = any(_is_lib32(p) for p in installed if p in conflicts or "mesa" in p)
    for package in dict.fromkeys(driver.get("packages") or []):
        if package not in available and _is_lib32(package) and not has_lib32:
            plan.skipped.append(package)
        else:
            plan.install.append(package)
    # Back to Manjaro's mesa: each split package of mesa-big conflicts with
    # Manjaro's namesake, so asking for that brings Pamac to replace it.
    if "mesa" in plan.install:
        for package in sorted(conflicts):
            namesake = package.removesuffix("-big")
            if package.endswith("-big") and namesake not in plan.install + plan.skipped:
                plan.install.append(namesake)
    return plan


class MesaManager(BaseManager):
    """Manager for handling Mesa drivers."""

    def __init__(self) -> None:
        super().__init__()
        self.drivers = MESA_DRIVERS.copy()

    def get_available_drivers(self, installed: Collection[str]) -> list[dict]:
        """The variants of ``mesa_drivers.json``, the one in use ``active``."""
        active = self.active_driver(installed)
        return [{**driver, "active": driver["id"] == active} for driver in self.drivers]

    def active_driver(self, installed: Collection[str]) -> str:
        """The id of the variant in use, "stable" when none is recognized."""
        for driver in self.drivers:
            if driver.get("detect_package", driver["packages"][0]) in installed:
                return driver["id"]
        return "stable"

    def find_driver(self, driver_id: str) -> dict | None:
        """The ``mesa_drivers.json`` entry with this id."""
        return next((d for d in self.drivers if d.get("id") == driver_id), None)

    def plan_switch(self, driver: dict) -> MesaSwitchPlan:
        """Plan switching to *driver*; read-only, needs no root."""
        lists = pacman.shared_lists()
        return plan_mesa_switch(
            driver, lists.installed(), lists.repositories().packages
        )
