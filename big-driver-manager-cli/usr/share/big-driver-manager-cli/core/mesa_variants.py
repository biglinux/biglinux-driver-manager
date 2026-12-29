"""The Mesa variants, and what switching to one asks Pamac to install.

Switching asks for the variant's packages and nothing else: Pamac finds what
they replace, shows it and asks before anything changes. This program never
asks for a removal, which in cascade would take the whole desktop with
``mesa``.
"""

import functools
import json
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from core import pacman

_DATA = Path(__file__).resolve().parent.parent / "assets" / "mesa_drivers.json"


@functools.cache
def variants() -> tuple[dict, ...]:
    """The entries of ``mesa_drivers.json``, in the order they are detected."""
    return tuple(json.loads(_DATA.read_text(encoding="utf-8")))


def find(variant: str) -> dict | None:
    return next((entry for entry in variants() if entry["id"] == variant), None)


def active(installed: Collection[str]) -> str:
    """The id of the variant in use, "stable" when none is recognized."""
    for entry in variants():
        if entry["detect_package"] in installed:
            return entry["id"]
    return "stable"


def with_active(installed: Collection[str]) -> list[dict]:
    """The variants, the one in use marked ``active``."""
    in_use = active(installed)
    return [{**entry, "active": entry["id"] == in_use} for entry in variants()]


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


def _is_lib32(package: str) -> bool:
    return package.startswith("lib32-")


def plan_switch(
    variant: dict, installed: Collection[str], available: Collection[str]
) -> MesaSwitchPlan:
    """*installed* and *available* name the system's and the repositories'
    packages."""
    plan = MesaSwitchPlan(driver_id=variant["id"], name=variant["name"])
    conflicts = set(variant["conflicts"]).intersection(installed)
    has_lib32 = any(_is_lib32(p) for p in installed if p in conflicts or "mesa" in p)
    for package in variant["packages"]:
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


def plan_switch_here(variant: dict) -> MesaSwitchPlan:
    """plan_switch for the running system."""
    lists = pacman.shared_lists()
    return plan_switch(variant, lists.installed(), lists.repositories().packages)
