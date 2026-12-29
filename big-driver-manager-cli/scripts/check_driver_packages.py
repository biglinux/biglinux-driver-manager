#!/usr/bin/env python3
"""List the packages of the driver database that no longer exist.

Looks for each one in the enabled pacman repositories and, when absent there, in
the AUR. Exits with status 1 when a package is in neither, so a renamed or
removed one is found before a person asks for it.
"""

import json
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from itertools import batched
from pathlib import Path

sys.path.insert(
    0, str(Path(__file__).resolve().parent.parent / "usr/share/big-driver-manager-cli")
)
from core import driver_database

_AUR_RPC = "https://aur.archlinux.org/rpc/v5/info"
_NAMES_PER_REQUEST = 100  # the address of a request has a length limit


def _in_repositories() -> set[str]:
    listed = subprocess.run(
        ["pacman", "-Slq"], capture_output=True, text=True, check=True
    )
    return set(listed.stdout.split())


def _in_aur(packages: list[str]) -> set[str]:
    found: set[str] = set()
    for names in batched(packages, _NAMES_PER_REQUEST):
        query = urllib.parse.urlencode([("arg[]", name) for name in names])
        with urllib.request.urlopen(f"{_AUR_RPC}?{query}", timeout=30) as response:
            found.update(entry["Name"] for entry in json.load(response)["results"])
    return found


def main() -> int:
    entries = defaultdict(list)
    for entry in driver_database.load().entries():
        entries[entry.package].append(f"{entry.category}/{entry.name}")
    outside = sorted(entries.keys() - _in_repositories())
    aur = _in_aur(outside)
    missing = [package for package in outside if package not in aur]
    for package in missing:
        print(f"{package}: {', '.join(entries[package])}")
    print(
        f"{len(entries) - len(outside)} in the repositories, {len(aur)} only in the "
        f"AUR, {len(missing)} missing"
    )
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
