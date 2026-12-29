"""The kernels installed on this system and offered by its repositories, and
which one is running."""

import functools
import platform
import re
import subprocess
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Required, TypedDict

from core import kernel_names, kernel_packages, lts_kernels, pacman, pamac_window
from core.i18n import _
from core.logging_config import get_logger
from core.operation import Operation
from core.subprocess_env import CommandError

_logger = get_logger("Kernels")


class KernelInfo(TypedDict, total=False):
    name: Required[str]
    version: Required[str]
    installed: Required[bool]
    repository: str
    rt: bool
    lts: bool
    xanmod: bool
    cachyos: bool
    opt_level: str
    # Installed, and no longer in the repositories: it gets no updates.
    obsolete: bool
    # "local": package not in the enabled repos (third-party/self-built);
    # "manual": kernel installed outside pacman (no package at all);
    # "unknown": missing from repositories that were read only in part
    source: str
    kver: str
    big: bool
    # An installed kernel the repositories offer: ``version`` is theirs.
    installed_version: str


@dataclass(frozen=True)
class RunningKernel:
    """The kernel package a removal must keep: ``certain`` when it is known to
    be the running one, not when it only may be, after an update."""

    package: str
    certain: bool

    @property
    def refusal(self) -> str:
        """Why it is not removed, and what lets the person remove it."""
        text = (
            _(
                "{} is the running kernel. Start the computer with another kernel to remove it."
            )
            if self.certain
            else _(
                "{} may be the running kernel, which was updated. Restart the "
                "computer before removing it."
            )
        )
        return text.format(self.package)


def _is_older(version: str, running_version: str) -> bool:
    """Whether a package version comes before the running release, of another
    series; one vercmp cannot compare is not called older."""
    if (
        kernel_names.release_identity(version)[0]
        == kernel_names.release_identity(running_version)[0]
    ):
        return False
    result = subprocess.run(
        ["vercmp", version, running_version],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() == "-1"


class Kernels:
    """The kernels pacman and /usr/lib/modules show, read when asked."""

    def __init__(self, packages: pacman.PackageLists | None = None) -> None:
        self.packages = packages or pacman.shared_lists()
        self._modules_dir = kernel_packages.MODULES_DIR
        # Why the last search saw only part of the repositories.
        self.repository_errors: list[str] = []

    @functools.cached_property
    def lts_series(self) -> list[str]:
        return lts_kernels.lts_series()

    def get_running_kernel(self) -> str:
        """The release that is running, e.g. "6.12.10-1-MANJARO"."""
        return platform.release()

    def running_kernel_owner(self) -> str:
        """The package that owns the running kernel's image, as pacman knows it.

        /usr/lib/modules/$(uname -r)/vmlinuz is installed by exactly one
        kernel package, whatever its name (linux618, linux-big72, a
        self-built one), so this does not depend on any naming rule. "" when
        no package owns it (a kernel installed by hand).
        """
        image = Path(self._modules_dir) / self.get_running_kernel() / "vmlinuz"
        return pacman.file_owner(image)

    def running_kernel_in(self, packages: list[str]) -> RunningKernel | None:
        """The running kernel's package if *packages* would remove it.

        Asked two ways, so that one going wrong is not enough to remove it:
        the package that owns the running image, and the name the kernel
        list gives the running kernel. Like mhwd-kernel, which refuses to
        remove the current kernel: pacman itself would do it without a word.
        After its update neither the image nor its directory is left and the
        name is a guess: any kernel that could be the running one is refused.
        """
        known = {self.running_kernel_owner(), self._running_kernel_by_directory()}
        known -= {"", None}
        for package in sorted(known.intersection(packages)):
            return RunningKernel(package, certain=True)
        likely = {self.get_running_kernel_package()}
        if not known:
            likely |= self._could_be_running()
        for package in sorted(likely.intersection(packages)):
            return RunningKernel(package, certain=False)
        return None

    def _running_kernel_by_directory(self) -> str | None:
        """The pkgbase in the running release's own directory, the release
        itself for a kernel installed outside pacman, None without one."""
        running_version = self.get_running_kernel()
        for entry in kernel_packages.scan_module_kernels(self._modules_dir):
            if entry.release == running_version:
                return entry.package or running_version
        return None

    def get_running_kernel_package(self) -> str:
        """The running kernel's package, "" when it cannot be told. A guess
        between its update and the restart: running_kernel_in guards a
        removal."""
        exact = self._running_kernel_by_directory()
        if exact is not None:
            return exact

        running_version = self.get_running_kernel()
        # Updated and not restarted yet: neither its directory nor its version
        # is left, only the series and the flavor the release names.
        series, words = kernel_names.release_identity(running_version)
        family = self._running_family()
        matching = []
        for kernel in family:
            kernel_series, flavor = kernel_names.package_identity(kernel["name"])
            if kernel_series in ("", series) and flavor <= words:
                matching.append((len(flavor), kernel))
        # linux618 fits a linux618-rt release too: the most specific name wins.
        most = max((count for count, _kernel in matching), default=0)
        fitting = [kernel for count, kernel in matching if count == most]
        same_version = [
            kernel
            for kernel in fitting or family
            if re.split(r"[-+]", running_version)[0] == kernel["version"].split("-")[0]
        ]
        fitting = same_version or fitting
        if len(fitting) > 1:
            fitting = [
                k for k in fitting if kernel_names.package_identity(k["name"])[0]
            ]
        if not fitting and running_version.endswith(
            kernel_names.BIG_KERNEL_RELEASE_SUFFIX
        ):
            fitting = family
        return fitting[0]["name"] if len(fitting) == 1 else ""

    def _running_family(self) -> list[KernelInfo]:
        """The installed kernel packages the running release can belong to: a
        "-big" release is a BigLinux kernel, and no other is (7.3.1-1-big and
        linux73 have the same version)."""
        big = self.get_running_kernel().endswith(kernel_names.BIG_KERNEL_RELEASE_SUFFIX)
        return [
            kernel
            for kernel in self.get_installed_kernels()
            if kernel_names.is_big_kernel(kernel["name"]) == big
            and kernel.get("source") != "manual"
        ]

    def _could_be_running(self) -> set[str]:
        """The installed kernels the running one can have been updated to: of
        its series, or newer when the name holds no series (linux-zen)."""
        running_version = self.get_running_kernel()
        series, _words = kernel_names.release_identity(running_version)
        return {
            kernel["name"]
            for kernel in self._running_family()
            if (named := kernel_names.package_identity(kernel["name"])[0]) == series
            or (not named and not _is_older(kernel["version"], running_version))
        }

    def _kernel(self, name: str, version: str, installed: bool) -> KernelInfo:
        """A kernel with what its name says of it."""
        kernel: KernelInfo = {
            "name": name,
            "version": version,
            "installed": installed,
        }
        if "-rt" in name:
            kernel["rt"] = True
        # linux618 says nothing of its support: kernel.org does.
        series = re.fullmatch(r"linux(\d+)", name)
        if "-lts" in name or (series and series[1] in self.lts_series):
            kernel["lts"] = True
        if "xanmod" in name:
            kernel["xanmod"] = True
        if "-cachyos" in name:
            kernel["cachyos"] = True
        if kernel_names.is_big_kernel(name):
            kernel["big"] = True
        build = re.search(r"-x64v(\d)", name)
        if build:
            kernel["opt_level"] = build[1]
        return kernel

    def get_installed_kernels(self) -> list[KernelInfo]:
        """The packages named as kernels, and whatever else /usr/lib/modules
        holds: kernels with unusual names (linux72-comm, self-built packages)
        and kernels installed without a package."""
        versions = self.packages.installed()
        kernels = {
            name: self._kernel(name, version, installed=True)
            for name, version in versions.items()
            if kernel_names.is_kernel(name)
        }
        for entry in kernel_packages.scan_module_kernels(self._modules_dir):
            release, package = entry
            if not package:
                kernel = self._kernel(release, release, installed=True)
                kernel["source"] = "manual"
                kernel["kver"] = release
                kernels[release] = kernel
            # The pkgbase of a removed package, left behind, is not a kernel.
            elif package not in kernels and package in versions:
                kernels[package] = self._kernel(
                    package, versions[package], installed=True
                )
        return list(kernels.values())

    def offered_packages(self) -> dict[str, pacman.RepositoryPackage]:
        """The packages the repositories offer. ``repository_errors`` then says
        why it is not all of them."""
        try:
            offered, self.repository_errors = self.packages.repositories()
        except CommandError as error:
            offered, self.repository_errors = {}, [str(error)]
        return offered

    def get_kernels(self) -> list[KernelInfo]:
        """Every kernel installed or offered, by name. CachyOS kernels are
        shown once installed, never offered."""
        kernels = {kernel["name"]: kernel for kernel in self.get_installed_kernels()}
        offered = self.offered_packages()
        if not self.repository_errors and not any(map(kernel_names.is_kernel, offered)):
            self.repository_errors = [_("No kernels found.")]
        for name, package in offered.items():
            if not kernel_names.is_kernel(name):
                continue
            kernel = self._kernel(name, package.version, installed=name in kernels)
            kernel["repository"] = package.repository
            if name in kernels:
                kernel["installed_version"] = kernels[name]["version"]
            elif kernel.get("cachyos"):
                continue
            kernels[name] = kernel
        for name, kernel in kernels.items():
            if kernel.get("repository") or kernel.get("source") == "manual":
                continue
            if self.repository_errors:
                # A kernel that left them, or one that was never there?
                kernel["source"] = "unknown"
            elif self._was_offered(name, offered):
                kernel["obsolete"] = True
            else:
                kernel["source"] = "local"
        return sorted(kernels.values(), key=lambda kernel: kernel["name"])

    @staticmethod
    def _was_offered(name: str, offered: Collection[str]) -> bool:
        """Whether *name*, absent from *offered*, left the repositories: not a
        self-built or third-party kernel, nor a BigLinux series on a system
        without the repository that has them."""
        if kernel_names.is_big_kernel(name):
            return (
                name != kernel_names.BIG_KERNEL and kernel_names.BIG_KERNEL in offered
            )
        return kernel_names.is_kernel(name)

    def installed_modules(self, kernel_name: str) -> list[str]:
        """Installed packages that are modules of *kernel_name*.

        A plain ``<kernel>-`` prefix match also catches *other kernels* that
        share it: linux72 would take linux72-comm and linux72-comm-headers
        (possibly the running kernel) on removal. Those are excluded, and so is
        the LTS kernel of the same name, which can be a metapackage
        (linux-big-lts). So are Manjaro's -meta packages (linux-lts-zfs-meta),
        which follow a linuxNN of its own. A kernel named plain linux shares
        its prefix with linux-firmware and the like: only known modules count
        as its own.
        """
        prefix = f"{kernel_name}-"
        others = [f"{kernel_name}-lts"] + [
            k["name"]
            for k in self.get_installed_kernels()
            if k["name"] != kernel_name and k["name"].startswith(prefix)
        ]
        modules = [
            name
            for name in self.packages.installed()
            if name.startswith(prefix)
            and not name.endswith("-meta")
            and not any(name == o or name.startswith(f"{o}-") for o in others)
        ]
        if kernel_name != "linux":
            return modules
        return [m for m in modules if kernel_names.is_module(m.removeprefix("linux"))]

    def remove(self, operation: Operation, packages: list[str]) -> bool:
        """Remove kernels, given with their modules, in one Pamac transaction."""
        # Checked where Pamac is opened, and not only by the callers.
        running = self.running_kernel_in(packages)
        if running:
            _logger.warning("Refusing to remove %s", running.package)
            return operation.fail(running.refusal)
        return pamac_window.apply(operation, remove=packages)
