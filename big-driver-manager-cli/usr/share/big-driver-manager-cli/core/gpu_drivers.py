"""Video drivers for the interface, decided by core.gpu instead of mhwd.

The video page lists them (get_video_drivers) and acts on them
(install/switch/remove_driver). The packages change in one Pamac
transaction, from ``big-driver-manager-cli gpu plan --json``; after an
install ``gpu configure`` sets up the system files as root, through pkexec,
and loads the module. Live media keep ``gpu install`` and ``gpu remove``,
which use pacman.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path

from core import (
    gpu_fallback,
    gpu_plan,
    kernel_packages,
    nvidia_branches,
    pacman,
    pci,
    running_system,
)
from core.base_manager import PACKAGE_FILE_RE, BaseManager
from core.i18n import _
from core.logging_config import get_logger
from core.privileged import CLI_BIN
from core.subprocess_env import CommandError

_logger = get_logger("GpuDriverManager")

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


class GpuDriverManager(BaseManager):
    """Lists and changes video drivers through big-driver-manager-cli."""

    def __init__(self) -> None:
        super().__init__()
        self._logger = _logger

    def get_video_drivers(self) -> list[VideoDriver]:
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

    def install_driver(
        self,
        driver: VideoDriver,
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
    ) -> None:
        branch = ["--nvidia-branch", driver.branch] if driver.branch else []
        if running_system.LIVE_MARKER.exists():
            self.run_cli_command(
                ["gpu", "install", *branch],
                status_callback,
                output_callback,
                complete_callback,
                _("Installing {}").format(driver.display_name),
            )
            return
        self._thread_launcher(
            self._install_with_pamac,
            (branch, status_callback, output_callback, complete_callback),
        )

    def _install_with_pamac(
        self,
        branch: list[str],
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
    ) -> None:
        self._apply_plan(
            self._plan(branch, output_callback),
            status_callback,
            output_callback,
            complete_callback,
        )

    def repair_driver(
        self,
        driver: VideoDriver,
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
    ) -> None:
        """install_driver for a driver that does not start. The packages it
        needs that are installed already are written again, which restores
        the files a broken update lost."""
        if running_system.LIVE_MARKER.exists():
            self.install_driver(
                driver, status_callback, output_callback, complete_callback
            )
            return
        self._thread_launcher(
            self._repair, (driver, status_callback, output_callback, complete_callback)
        )

    def _repair(
        self,
        driver: VideoDriver,
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
    ) -> None:
        branch = ["--nvidia-branch", driver.branch] if driver.branch else []
        plan = self._plan(branch, output_callback)
        # The restart that ends a repair loads the driver, and the package
        # hook sets a new branch up inside Pamac's transaction: gpu configure,
        # a second password, is only needed to clear a nouveau fallback kept
        # for every boot, which would block the repaired driver.
        configure = gpu_fallback.persisted_reason(Path("/")) is not None
        if plan is None or plan["missing"] or plan["replace"]:
            self._apply_plan(
                plan, status_callback, output_callback, complete_callback, configure
            )
            return
        # The installed packages are written again from the repositories'
        # files, in the same reviewed transaction that installs the absent
        # ones by name: a system an update left half done must show what
        # changes before anything does.
        installed = pacman.installed_versions()
        present = [name for name in plan["install"] if name in installed]
        absent = [name for name in plan["install"] if name not in installed]
        files = (
            self._repository_files(present, installed, output_callback)
            if present
            else []
        )
        if files is None:
            if complete_callback:
                complete_callback(False)
            return
        self._pamac_transaction(
            absent + files,
            [],
            [],
            status_callback,
            output_callback,
            complete_callback,
            configure_gpu=configure,
        )

    def _repository_files(
        self,
        packages: list[str],
        installed: dict[str, str],
        output_callback: Callable | None,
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
        files = [
            offered[name].location
            for name in packages
            if name in offered and PACKAGE_FILE_RE.fullmatch(offered[name].location)
        ]
        if newer:
            self.last_error_hint = _(
                "The repositories have newer versions of {}: update the system "
                "first, then repair the driver."
            ).format(" ".join(newer))
        elif len(files) < len(packages):
            self.last_error_hint = _(
                "The repositories did not list the driver's packages."
            )
        else:
            return files
        self._output(output_callback, self.last_error_hint)
        return None

    def _apply_plan(
        self,
        plan: dict | None,
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
        configure_gpu: bool = True,
    ) -> None:
        """The plan's packages in one Pamac transaction, then, with
        *configure_gpu*, gpu configure as root."""
        if plan is None or plan["missing"]:
            if plan is not None:
                self.last_error_hint = _(
                    "NVIDIA driver packages missing from the repositories: {}"
                ).format(" ".join(plan["missing"]))
            if complete_callback:
                complete_callback(False)
            return
        self._pamac_transaction(
            plan["install"],
            plan["replace"],
            [],
            status_callback,
            output_callback,
            complete_callback,
            configure_gpu=configure_gpu,
        )

    def _plan(self, branch: list[str], output_callback: Callable | None) -> dict | None:
        """``gpu plan --json`` of the command line, run as the user."""
        self.last_error_hint = None
        cmd = [CLI_BIN, "gpu", "plan", "--json", *branch]
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=120, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            self._output(output_callback, _("Error: {}").format(error))
            return None
        if result.returncode != 0:
            self.last_error_hint = result.stderr.strip()
            self._output(output_callback, self.last_error_hint)
            return None
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as error:
            self._output(output_callback, _("Error: {}").format(error))
            return None

    def remove_driver(
        self,
        driver: VideoDriver,
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
    ) -> None:
        if not driver.branch:
            self.run_pamac_installer(
                remove=driver.packages,
                status_callback=status_callback,
                output_callback=output_callback,
                complete_callback=complete_callback,
            )
            return
        if running_system.LIVE_MARKER.exists():
            # Live media stay on pacman: the root command line removes it.
            self.run_cli_command(
                ["gpu", "remove"],
                status_callback,
                output_callback,
                complete_callback,
                _("Removing {}").format(driver.display_name),
            )
            return
        self._thread_launcher(
            self._remove_nvidia, (status_callback, output_callback, complete_callback)
        )

    def _remove_nvidia(
        self,
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
    ) -> None:
        packages = nvidia_branches.nvidia_removal(
            pacman.installed_versions(), kernel_packages.installed_kernels()
        )
        # The package hook clears the driver's files inside the transaction.
        self._pamac_transaction(
            [], packages, [], status_callback, output_callback, complete_callback
        )
