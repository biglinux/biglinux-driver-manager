"""The video drivers the interface offers, and their installation.

The packages change in one Pamac transaction, from ``big-driver-manager-cli gpu
plan --json``; after an install ``gpu configure`` sets up the system files as
root, through pkexec, and loads the module. Live media keep ``gpu install`` and
``gpu remove``, which use pacman.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from core import (
    gpu_fallback,
    gpu_plan,
    kernel_packages,
    nvidia_branches,
    pacman,
    pamac_window,
    pci,
    root_command,
    running_system,
)
from core.i18n import _
from core.logging_config import get_logger
from core.operation import Operation
from core.privileged import CLI_BIN, cli_command
from core.subprocess_env import CommandError

_logger = get_logger("GpuDrivers")

VM_DRIVER = "video-virtualmachine"
_PRIORITY = {"current": 3, "580xx": 2, "470xx": 1}


def driver_name(branch: str) -> str:
    """Config-style name the interface already knows: video-nvidia, video-nvidia-580xx."""
    return f"video-{nvidia_branches.BRANCHES[branch].module}"


@dataclass
class VideoDriver:
    """One installable video driver, named as mhwd named its configurations."""

    name: str
    version: str = ""
    free_driver: bool = False
    info: str = ""
    priority: int = 0
    installed: bool = False
    compatible: bool = False
    recommended: bool = False
    branch: str | None = None  # NVIDIA branch, None for the VM guest tools
    packages: tuple[str, ...] = ()
    module: str = ""  # the NVIDIA module this card takes, open or proprietary

    @property
    def is_nvidia(self) -> bool:
        return self.branch is not None

    @property
    def display_name(self) -> str:
        """The name people read: the NVIDIA branch, or the guest tools."""
        if self.branch == "current":
            return _("NVIDIA driver")
        if self.branch:
            return _("NVIDIA {} driver").format(self.branch)
        if self.name == VM_DRIVER:
            return _("Virtual machine guest tools")
        return self.name.replace("-", " ")


def list_video_drivers(
    devices: list[pci.PciDevice],
    chips: dict[str, nvidia_branches.NvidiaChip],
    installed: Collection[str],
    virtualization: str | None,
    versions: dict[str, str] | None = None,
) -> list[VideoDriver]:
    drivers: list[VideoDriver] = []
    has_nvidia = any(
        d.vendor == pci.VENDOR_NVIDIA for d in pci.display_devices(devices)
    )
    if has_nvidia:
        choice = nvidia_branches.choose_nvidia(devices, chips)
        versions = versions or {}
        for branch_name, branch in nvidia_branches.BRANCHES.items():
            utils = branch.utils[0]
            info = _("NVIDIA proprietary driver")
            if not branch.wayland:
                info = _("NVIDIA proprietary driver, X11 only")
            drivers.append(
                VideoDriver(
                    name=driver_name(branch_name),
                    version=versions.get(utils, ""),
                    info=info,
                    priority=_PRIORITY[branch_name],
                    installed=utils in installed,
                    compatible=branch_name in choice.compatible,
                    recommended=branch_name == choice.branch,
                    branch=branch_name,
                    module=branch.open_module
                    if choice.open_capable and branch.open_module
                    else branch.module,
                )
            )
    guests = gpu_plan.VM_GUESTS.get(virtualization or "")
    if guests:
        packages = guests[0]
        drivers.append(
            VideoDriver(
                name=VM_DRIVER,
                free_driver=True,
                info=_("Virtual machine guest tools"),
                installed=all(p in installed for p in packages),
                compatible=True,
                recommended=True,
                packages=packages,
            )
        )
    return drivers


def compiles_module(module: str, kernels: list[str], repo: Collection[str]) -> bool:
    """Installing the NVIDIA *module* builds it on this computer: the
    repositories lack it for one of the kernels."""
    return any(f"{kernel}-{module}" not in repo for kernel in kernels)


def get_video_drivers() -> list[VideoDriver]:
    """Raises CommandError when pacman cannot list what is installed."""
    lists = pacman.shared_lists()
    installed = lists.installed()
    try:
        offered = lists.repositories().packages
    except CommandError as error:  # the drivers are listed without a version
        _logger.warning("%s", error)
        offered = {}
    utils = [branch.utils[0] for branch in nvidia_branches.BRANCHES.values()]
    return list_video_drivers(
        pci.scan_pci(),
        nvidia_branches.load_supported_gpus(),
        installed,
        running_system.detect_virtualization(),
        {
            name: offered[name].version.rsplit("-", 1)[0]
            for name in utils
            if name in offered
        },
    )


def _branch_option(driver: VideoDriver) -> list[str]:
    return ["--nvidia-branch", driver.branch] if driver.branch else []


def install_driver(operation: Operation, driver: VideoDriver) -> bool:
    if running_system.LIVE_MARKER.exists():
        return root_command.run(
            operation,
            cli_command(["gpu", "install", *_branch_option(driver)]),
            _("Installing {}").format(driver.display_name),
        )
    plan = _plan(operation, driver)
    return plan is not None and _apply_plan(operation, plan, configure=True)


def repair_driver(operation: Operation, driver: VideoDriver) -> bool:
    """install_driver for a driver that does not start. The packages it
    needs that are installed already are written again, which restores the
    files a broken update lost."""
    if running_system.LIVE_MARKER.exists():
        return install_driver(operation, driver)
    plan = _plan(operation, driver)
    if plan is None:
        return False
    # The restart that ends a repair loads the driver, and the package hook
    # sets a new branch up inside Pamac's transaction: gpu configure, a second
    # password, is only needed to clear a nouveau fallback kept for every
    # boot, which would block the repaired driver.
    configure = gpu_fallback.persisted_reason(Path("/")) is not None
    if plan["missing"] or plan["replace"]:
        return _apply_plan(operation, plan, configure=configure)
    # The installed packages are written again from the repositories' files,
    # in the same reviewed transaction that installs the absent ones by name:
    # a system an update left half done must show what changes before anything
    # does.
    installed = pacman.installed_versions()
    present = [name for name in plan["install"] if name in installed]
    absent = [name for name in plan["install"] if name not in installed]
    files = _repository_files(operation, present, installed) if present else []
    return files is not None and _apply(
        operation, install=absent + files, configure=configure
    )


def remove_driver(operation: Operation, driver: VideoDriver) -> bool:
    if not driver.branch:
        return pamac_window.apply(operation, remove=driver.packages)
    if running_system.LIVE_MARKER.exists():
        return root_command.run(
            operation,
            cli_command(["gpu", "remove"]),
            _("Removing {}").format(driver.display_name),
        )
    # The package hook clears the driver's files inside the transaction.
    return pamac_window.apply(
        operation,
        remove=nvidia_branches.nvidia_removal(
            pacman.installed_versions(), kernel_packages.installed_kernels()
        ),
    )


def _plan(operation: Operation, driver: VideoDriver) -> dict | None:
    """``gpu plan --json`` of the command line, run as the user."""
    result = subprocess.run(
        [CLI_BIN, "gpu", "plan", "--json", *_branch_option(driver)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        operation.fail(result.stderr.strip())
        return None
    return json.loads(result.stdout)


def _apply_plan(operation: Operation, plan: dict, *, configure: bool) -> bool:
    if plan["missing"]:
        return operation.fail(
            _("NVIDIA driver packages missing from the repositories: {}").format(
                " ".join(plan["missing"])
            )
        )
    return _apply(
        operation,
        install=plan["install"],
        remove=plan["replace"],
        configure=configure,
    )


def _apply(
    operation: Operation,
    *,
    install: Sequence[str],
    remove: Sequence[str] = (),
    configure: bool,
) -> bool:
    """The packages in one Pamac transaction, none when there is nothing to
    change, then, with *configure*, ``gpu configure`` as root."""
    if (install or remove) and not pamac_window.apply(
        operation, install=install, remove=remove
    ):
        return False
    if not configure:
        return True
    if root_command.run(
        operation, cli_command(["gpu", "configure"]), _("Graphics driver setup")
    ):
        return True
    return operation.fail(
        _(
            "Setting up the graphics driver failed: run "
            "'big-drivers gpu configure' as administrator to finish."
        )
    )


def _repository_files(
    operation: Operation, packages: list[str], installed: dict[str, str]
) -> list[str] | None:
    """The files of *packages* at the version installed: given names,
    pamac-installer skips what is installed; given these, it writes them
    again. None when a repository has another version, which written alone
    would be a partial upgrade."""
    offered = pacman.repository_files(packages)
    newer = [
        name
        for name, file in offered.items()
        if name in packages and file.version != installed[name]
    ]
    if newer:
        operation.fail(
            _(
                "The repositories have newer versions of {}: update the system "
                "first, then repair the driver."
            ).format(" ".join(newer))
        )
        return None
    files = [
        offered[name].location
        for name in packages
        if name in offered
        and pamac_window.PACKAGE_FILE_RE.fullmatch(offered[name].location)
    ]
    if len(files) < len(packages):
        operation.fail(_("The repositories did not list the driver's packages."))
        return None
    return files
