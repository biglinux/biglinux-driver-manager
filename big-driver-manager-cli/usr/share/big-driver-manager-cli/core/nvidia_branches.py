"""The branches of the NVIDIA proprietary driver: which one each chip takes,
and which packages each one is.

NVIDIA's own supported-gpus.json (shipped by nvidia-driver-assistant) says the
legacy branch a chip belongs to, whether it runs the open kernel module and
whether it supports runtime power management.
"""

from __future__ import annotations

import json
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

from core import kernel_packages, pci, running_system
from core.i18n import _
from core.logging_config import get_logger

_logger = get_logger("NvidiaBranches")
# In the order they unload: each one uses the ones after it.
KERNEL_MODULES = ("nvidia_drm", "nvidia_uvm", "nvidia_modeset", "nvidia")
# "install" refuses an explicit modprobe, which "blacklist" lets through.
MODULES_BLOCKED = "".join(
    f"blacklist {module}\ninstall {module} /bin/false\n" for module in KERNEL_MODULES
)

SUPPORTED_GPUS_JSON = running_system.overridable(
    "BDM_SUPPORTED_GPUS",
    "/usr/share/nvidia-driver-assistant/supported-gpus/supported-gpus.json",
)


@dataclass(frozen=True)
class NvidiaChip:
    devid: str
    name: str
    legacy_branch: str | None
    features: frozenset[str]


@dataclass(frozen=True)
class DriverBranch:
    name: str
    utils: tuple[str, ...]
    lib32: tuple[str, ...]
    module: str
    open_module: str | None
    dkms: str
    open_dkms: str | None
    opencl: str  # works only with the module of its own version
    wayland: bool

    def flavor(self, open_module: bool) -> tuple[str, str]:
        """The kernel module's package suffix and its DKMS package: of the open
        module when asked and the branch has one, else of the proprietary."""
        if open_module and self.open_module and self.open_dkms:
            return self.open_module, self.open_dkms
        return self.module, self.dkms


# Newest first: choose_nvidia takes the first that drives every chip.
BRANCHES: dict[str, DriverBranch] = {
    "current": DriverBranch(
        "current",
        ("nvidia-utils", "nvidia-settings"),
        ("lib32-nvidia-utils",),
        "nvidia",
        "nvidia-open",
        "nvidia-dkms",
        "nvidia-open-dkms",
        "opencl-nvidia",
        True,
    ),
    "580xx": DriverBranch(
        "580xx",
        ("nvidia-580xx-utils", "nvidia-580xx-settings"),
        ("lib32-nvidia-580xx-utils",),
        "nvidia-580xx",
        "nvidia-580xx-open",
        "nvidia-580xx-dkms",
        "nvidia-580xx-open-dkms",
        "opencl-nvidia-580xx",
        True,
    ),
    "470xx": DriverBranch(
        "470xx",
        ("nvidia-470xx-utils", "nvidia-470xx-settings"),
        ("lib32-nvidia-470xx-utils",),
        "nvidia-470xx",
        None,
        "nvidia-470xx-dkms",
        None,
        "opencl-nvidia-470xx",
        # 470 has no GBM: GNOME and Plasma fall back to their X11 session.
        False,
    ),
}
_BRANCH_ORDER = list(BRANCHES)


def load_supported_gpus(path: Path = SUPPORTED_GPUS_JSON) -> dict[str, NvidiaChip]:
    """Chips by device ID (lowercase, no 0x) from NVIDIA's supported-gpus.json."""
    try:
        chips = json.loads(path.read_text(encoding="utf-8"))["chips"]
    except (OSError, ValueError, KeyError) as error:
        _logger.warning("Cannot read %s: %s", path, error)
        return {}
    table: dict[str, NvidiaChip] = {}
    for chip in chips:
        devid = pci.plain_id(chip.get("devid", ""))
        if not devid or devid in table:
            continue
        table[devid] = NvidiaChip(
            devid=devid,
            name=chip.get("name", ""),
            legacy_branch=chip.get("legacybranch") or None,
            features=frozenset(f.lower() for f in chip.get("features", [])),
        )
    return table


@dataclass
class NvidiaChoice:
    branch: str | None  # key of BRANCHES; None when no chip has a usable driver
    open_module: bool = False
    runtime_pm: bool = False
    chips: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    # Every chip runs the open module (when the branch has one).
    open_capable: bool = False
    # Branches that drive every chip, newest first.
    compatible: list[str] = field(default_factory=list)
    # The branch that drives every chip but no session of the desktop: nouveau
    # takes the card, and an installed copy of the branch is removed.
    declined: str | None = None


# Besides its own branch, a chip of the current driver still runs on 580xx,
# the last branch with Maxwell, Pascal and Volta.
_ALSO_COMPATIBLE = {"current": ("580xx",), "580xx": (), "470xx": ()}


def _chip_branch(chip: NvidiaChip | None) -> tuple[str | None, bool, bool]:
    """(branch, open module, runtime PM) for one chip."""
    if chip is None:
        # Newer than the table: NVIDIA's rule is the current open driver.
        return "current", True, True
    runtime_pm = "runtimepm" in chip.features
    if not chip.legacy_branch:
        return "current", "kernelopen" in chip.features, runtime_pm
    major = chip.legacy_branch.split(".")[0]
    if major == "580":
        return "580xx", "kernelopen" in chip.features, runtime_pm
    if major == "470":
        return "470xx", False, runtime_pm
    return None, False, False


def choose_nvidia(
    devices: list[pci.PciDevice], chips: dict[str, NvidiaChip]
) -> NvidiaChoice:
    choice = NvidiaChoice(branch=None)
    branches, open_flags, pm_flags = [], [], []
    for device in devices:
        if device.vendor != pci.VENDOR_NVIDIA or not device.is_display:
            continue
        if not chips:
            # Without NVIDIA's table every chip would look "newer than the
            # table" and get the current open driver, which Maxwell, Pascal
            # and Kepler do not run. Choose nothing rather than guess.
            choice.unsupported.append(
                f"NVIDIA [10de:{device.device}] (supported-gpus.json missing)"
            )
            continue
        chip = chips.get(device.device)
        label = f"{chip.name if chip else 'NVIDIA'} [10de:{device.device}]"
        branch, open_module, runtime_pm = _chip_branch(chip)
        if branch is None:
            choice.unsupported.append(label)
            continue
        choice.chips.append(label)
        branches.append(branch)
        open_flags.append(open_module)
        pm_flags.append(runtime_pm)
    if branches:
        # The branches that drive every chip; the newest of them is chosen.
        # Chips no single branch drives (an Ada next to a Kepler) get none.
        per_chip = [{b, *_ALSO_COMPATIBLE[b]} for b in branches]
        common = set.intersection(*per_chip)
        choice.compatible = [b for b in _BRANCH_ORDER if b in common]
        if not choice.compatible:
            choice.unsupported += choice.chips
            choice.chips = []
            return choice
        choice.branch = choice.compatible[0]
        choice.open_capable = all(open_flags)
        has_open = BRANCHES[choice.branch].open_module is not None
        choice.open_module = has_open and choice.open_capable
        choice.runtime_pm = all(pm_flags)
    return choice


def force_branch(choice: NvidiaChoice, branch: str) -> None:
    """Use ``branch`` instead of the recommended one (the user chose it)."""
    if branch not in choice.compatible:
        raise ValueError(
            _(
                "NVIDIA {branch} does not drive this GPU (compatible: {compatible})"
            ).format(
                branch=branch, compatible=", ".join(choice.compatible) or _("none")
            )
        )
    choice.branch = branch
    choice.open_module = (
        BRANCHES[branch].open_module is not None and choice.open_capable
    )


def branch_packages(
    branch: DriverBranch, installed: Collection[str], kernels: list[str]
) -> list[str]:
    """Installed packages of ``branch``: userspace, DKMS and the module package
    of each kernel. Kernels by pkgbase, not by a "linux" prefix, which would
    take linux-firmware-nvidia for a module."""
    names = set(branch.utils) | set(branch.lib32) | {branch.dkms}
    if branch.open_dkms:
        names.add(branch.open_dkms)
    modules = [branch.module] + ([branch.open_module] if branch.open_module else [])
    names |= {f"{kernel}-{module}" for kernel in kernels for module in modules}
    # The kernel metapackages' module metapackages depend on the module: they
    # go with it.
    names |= {
        kernel_packages.module_metapackage(meta, module)
        for meta in kernel_packages.KERNEL_METAPACKAGES
        for module in modules
    }
    return sorted(names.intersection(installed))


def installed_branch(installed: Collection[str]) -> str | None:
    """The NVIDIA branch whose userspace is installed, if any."""
    for name, branch in BRANCHES.items():
        if branch.utils[0] in installed:
            return name
    return None


def installed_nvidia_packages(
    installed: Collection[str], kernels: list[str]
) -> list[str]:
    """Every installed package of any NVIDIA branch."""
    names: set[str] = set()
    for branch in BRANCHES.values():
        names.update(branch_packages(branch, installed, kernels))
    return sorted(names)


def nvidia_removal(installed: Collection[str], kernels: list[str]) -> list[str]:
    """What removing the NVIDIA proprietary driver takes: every package of
    any branch, and nvidia-prime, which depends on nvidia-utils."""
    packages = installed_nvidia_packages(installed, kernels)
    if packages and "nvidia-prime" in installed:
        packages.append("nvidia-prime")
    return packages


def supports(
    branch: str | None, card: pci.PciDevice, chips: dict[str, NvidiaChip]
) -> bool:
    """The branch drives the card; True without NVIDIA's table to tell."""
    return not chips or branch in choose_nvidia([card], chips).compatible
