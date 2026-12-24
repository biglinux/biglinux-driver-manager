"""
Big Driver Manager - Kernel Manager

This module provides functionality for managing Linux kernels
including listing, installing, and removing kernels.
"""

import json
import os
import platform
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypedDict
from urllib.request import Request, urlopen
from xml.etree import ElementTree

from core.base_manager import BaseManager
from core.constants import (
    BIG_KERNEL,
    BIG_KERNEL_RELEASE_SUFFIX,
    CACHYOS_PATTERNS,
    DEFAULT_LTS_VERSIONS,
    EXCLUDED_PATTERNS,
    KERNEL_ORG_FEED_URL,
    KERNEL_PATTERNS,
    REQUIRED_MODULE_SUFFIX_RE,
    is_big_kernel,
)
from core.i18n import _
from core.logging_config import get_logger
from core.package_manager import (
    PackageManager,
    fetch_repo_package_set,
    repository_read_errors,
)
from core.subprocess_env import subprocess_env


class KernelInfo(TypedDict, total=False):
    """Typed dictionary for kernel information."""

    name: str
    version: str
    installed: bool
    repository: str
    rt: bool
    lts: bool
    xanmod: bool
    cachyos: bool
    x64v: int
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
class KernelInstallPlan:
    """What installing a kernel will do, or why it must not be offered."""

    kernel: str
    packages: list[str] = field(default_factory=list)
    blocked_reason: str = ""
    # What the person must know before agreeing.
    warning: str = ""

    @property
    def allowed(self) -> bool:
        return not self.blocked_reason


@dataclass(frozen=True)
class RunningKernel:
    """The kernel package a removal must keep, and whether it is known to be
    the running one or only may be, after an update."""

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


def lts_cache_path() -> Path:
    """Where the last kernel.org LTS list is kept (respects XDG_CACHE_HOME)."""
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "big-driver-manager" / "lts_versions.json"


# Every Arch/Manjaro kernel package installs /usr/lib/modules/<kver>/vmlinuz
# plus a "pkgbase" file holding the package name — a name-independent way to
# find kernels (e.g. linux72-comm), including self-compiled ones.
MODULES_DIR = Path("/usr/lib/modules")


def scan_module_kernels(base: Path = MODULES_DIR) -> list[dict[str, str | None]]:
    """Return ``{"kver", "pkgbase"}`` for every bootable kernel in *base*.

    Directories without a ``vmlinuz`` are leftovers (e.g. an old ``build``
    link) and are skipped. ``pkgbase`` is None for kernels not installed by
    a package.
    """
    kernels: list[dict[str, str | None]] = []
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return kernels
    for entry in entries:
        if not (entry / "vmlinuz").exists():
            continue
        try:
            pkgbase = (entry / "pkgbase").read_text(encoding="utf-8").strip() or None
        except OSError:
            pkgbase = None
        kernels.append({"kver": entry.name, "pkgbase": pkgbase})
    return kernels


def kernel_identity(package: str) -> tuple[str, set[str]]:
    """The series and flavor a kernel package is named for: linux618-rt is
    ("618", {"rt"}), linux-zen ("", {"zen"}), linux-big73 ("73", set())."""
    match = re.fullmatch(r"linux(?:-big)?(\d*)(?:-(.+))?", package)
    if not match:
        return "", {package}
    return match[1], set(match[2].split("-")) if match[2] else set()


def release_identity(release: str) -> tuple[str, set[str]]:
    """The series of a kernel release or version, and the words after it, also
    without their numbers: 6.18.8-1-rt2-MANJARO is ("618", {"rt", "rt2", ...})."""
    series = re.match(r"(\d+)\.(\d+)", release)
    words = release.lower().split("-")[1:]
    return (
        f"{series[1]}{series[2]}" if series else "",
        {*words, *(word.rstrip("0123456789") for word in words)},
    )


def _is_older(version: str, running_version: str) -> bool:
    """Whether a package version comes before the running release, of another
    series; one vercmp cannot compare is not called older."""
    if release_identity(version)[0] == release_identity(running_version)[0]:
        return False
    result = subprocess.run(
        ["vercmp", version, running_version],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() == "-1"


class KernelManager(BaseManager):
    """Manager for handling Linux kernels."""

    def __init__(self, package_manager: PackageManager | None = None) -> None:
        """Initialize the kernel manager.

        Args:
            package_manager: Optional shared ``PackageManager`` instance.
                Defaults to ``PackageManager.get_default()`` so cache hits
                are shared across managers.
        """
        super().__init__()
        self._logger = get_logger("KernelManager")
        self.package_manager = package_manager or PackageManager.get_default()

        # Use patterns from constants
        self.kernel_patterns = KERNEL_PATTERNS
        self.excluded_patterns = EXCLUDED_PATTERNS
        self._modules_dir = MODULES_DIR
        self._lts_cache_file = lts_cache_path()
        # Why the last kernel or module search saw only part of the repositories.
        self.repository_errors: list[str] = []

        # LTS versions - lazy loaded to avoid blocking startup
        self._lts_versions = None

    @property
    def lts_versions(self) -> list[str]:
        """Get LTS versions, fetching from kernel.org if not cached."""
        if self._lts_versions is None:
            self._lts_versions = self._get_lts_kernel_versions()
        return list(self._lts_versions)

    def get_running_kernel(self) -> str:
        """
        Get the currently running kernel version string.

        Returns:
            The running kernel release string (e.g. "6.12.10-1-MANJARO").
        """
        return platform.release()

    def running_kernel_owner(self) -> str:
        """The package that owns the running kernel's image, as pacman knows it.

        /usr/lib/modules/$(uname -r)/vmlinuz is installed by exactly one
        kernel package, whatever its name (linux618, linux-big72, a
        self-built one), so this does not depend on any naming rule. "" when
        no package owns it (a kernel installed by hand) or pacman fails.
        """
        image = Path(self._modules_dir) / self.get_running_kernel() / "vmlinuz"
        try:
            result = subprocess.run(
                ["pacman", "-Qqo", str(image)],
                capture_output=True,
                text=True,
                check=False,
                env=subprocess_env(),
            )
        except OSError:
            return ""
        if result.returncode != 0:
            return ""
        return result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""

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
        for entry in scan_module_kernels(self._modules_dir):
            if entry["kver"] == running_version:
                return entry["pkgbase"] or running_version
        return None

    def get_running_kernel_package(self) -> str:
        """
        Get the package name of the currently running kernel.

        A guess between its update and the restart: running_kernel_in guards
        a removal.

        Returns:
            The package name of the running kernel, or empty string if not found.
        """
        exact = self._running_kernel_by_directory()
        if exact is not None:
            return exact

        running_version = self.get_running_kernel()
        # Updated and not restarted yet: neither its directory nor its version
        # is left, only the series and the flavor the release names.
        series, words = release_identity(running_version)
        family = self._running_family()
        matching = []
        for kernel in family:
            kernel_series, flavor = kernel_identity(kernel["name"])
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
            fitting = [k for k in fitting if kernel_identity(k["name"])[0]]
        if not fitting and running_version.endswith(BIG_KERNEL_RELEASE_SUFFIX):
            fitting = family
        return fitting[0]["name"] if len(fitting) == 1 else ""

    def _running_family(self) -> list[KernelInfo]:
        """The installed kernel packages the running release can belong to: a
        "-big" release is a BigLinux kernel, and no other is (7.3.1-1-big and
        linux73 have the same version)."""
        big = self.get_running_kernel().endswith(BIG_KERNEL_RELEASE_SUFFIX)
        return [
            kernel
            for kernel in self.get_installed_kernels()
            if is_big_kernel(kernel["name"]) == big and kernel.get("source") != "manual"
        ]

    def _could_be_running(self) -> set[str]:
        """The installed kernels the running one can have been updated to: of
        its series, or newer when the name holds no series (linux-zen)."""
        running_version = self.get_running_kernel()
        series, _words = release_identity(running_version)
        return {
            kernel["name"]
            for kernel in self._running_family()
            if (named := kernel_identity(kernel["name"])[0]) == series
            or (not named and not _is_older(kernel["version"], running_version))
        }

    def _get_lts_kernel_versions(self) -> list[str]:
        """
        Get a list of current LTS kernel versions from kernel.org.

        A successful result is cached on disk, so a machine that is offline
        (or behind a proxy/captive portal) keeps using the last known list
        instead of the hardcoded DEFAULT_LTS_VERSIONS, which ages with every
        new LTS release.

        Returns:
            List of LTS kernel versions as strings (e.g. "612" for 6.12).
        """
        lts_versions: list[str] = []
        try:
            req = Request(KERNEL_ORG_FEED_URL)
            with urlopen(req, timeout=5) as response:
                content = response.read()
                root = ElementTree.fromstring(content)
                for item in root.findall(".//item"):
                    title = item.find("title")
                    if title is not None and title.text and ": longterm" in title.text:
                        version_match = re.match(r"(\d+\.\d+).*: longterm", title.text)
                        if version_match:
                            version = version_match.group(1)
                            numeric_version = version.replace(".", "")
                            lts_versions.append(numeric_version)
        except (OSError, ValueError, ElementTree.ParseError) as e:
            self._logger.warning("Failed to get LTS kernel versions: %s", e)

        if lts_versions:
            self._logger.debug(f"Fetched LTS versions: {lts_versions}")
            self._save_lts_cache(lts_versions)
            return lts_versions

        # Feed unreachable or without longterm entries (e.g. a captive portal)
        cached = self._load_lts_cache()
        if cached:
            self._logger.info("Using cached LTS versions: %s", cached)
            return cached
        return DEFAULT_LTS_VERSIONS.copy()

    def _save_lts_cache(self, versions: list[str]) -> None:
        try:
            self._lts_cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._lts_cache_file.write_text(json.dumps(versions), encoding="utf-8")
        except OSError as e:
            self._logger.debug("Cannot write LTS cache: %s", e)

    def _load_lts_cache(self) -> list[str]:
        try:
            data = json.loads(self._lts_cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if isinstance(data, list) and all(
            isinstance(v, str) and v.isdigit() for v in data
        ):
            return data
        return []

    def get_installed_kernels(self) -> list[KernelInfo]:
        """
        Get a list of installed kernels.

        Combines packages whose names match the known kernel patterns with
        whatever /usr/lib/modules reports, so kernels with unusual names
        (linux72-comm, self-built packages) and kernels installed without a
        package are listed too.

        Returns:
            List of installed kernels with their information.
        """
        installed_packages = self.package_manager.get_installed_packages()
        versions = {p["name"]: p.get("version", "") for p in installed_packages}

        kernels: list[KernelInfo] = []
        seen: set[str] = set()
        for package in installed_packages:
            if self._is_kernel_package(package["name"]):
                kernel: KernelInfo = {
                    "name": package["name"],
                    "version": package["version"],
                    "installed": True,
                }
                self._add_kernel_flags(kernel)
                kernels.append(kernel)
                seen.add(package["name"])

        for entry in scan_module_kernels(self._modules_dir):
            pkgbase, kver = entry["pkgbase"], entry["kver"]
            if pkgbase:
                # A stale pkgbase of a removed package is not a kernel
                if pkgbase in seen or pkgbase not in versions:
                    continue
                kernel = {
                    "name": pkgbase,
                    "version": versions[pkgbase],
                    "installed": True,
                }
                seen.add(pkgbase)
            else:
                kernel = {
                    "name": kver,
                    "version": kver,
                    "installed": True,
                    "source": "manual",
                    "kver": kver,
                }
            self._add_kernel_flags(kernel)
            kernels.append(kernel)

        return kernels

    def get_available_kernels(self) -> list[KernelInfo]:
        """
        Get a list of available kernels from repositories.

        Returns:
            List of available kernels with their information.
        """
        # Single pacman query instead of one per pattern
        available_kernels = self._search_kernel_packages("linux")

        # Get installed kernels to mark them
        installed_kernels = self.get_installed_kernels()
        installed_versions = {k["name"]: k["version"] for k in installed_kernels}

        # Filter out duplicates and excluded patterns
        filtered_kernels = []
        seen_kernels = set()

        for kernel in available_kernels:
            kernel_name = kernel["name"]

            if any(
                re.search(exclude, kernel_name) for exclude in self.excluded_patterns
            ):
                continue

            # The same package can come from several repos (e.g. linux-big in
            # community-testing and community-stable). pacman -S installs from
            # the first repo in pacman.conf, which is also the first -Ss hit,
            # so only that one is offered.
            if kernel_name in seen_kernels:
                continue

            seen_kernels.add(kernel_name)
            kernel["installed"] = kernel_name in installed_versions
            if kernel["installed"]:
                kernel["installed_version"] = installed_versions[kernel_name]
            self._add_kernel_flags(kernel)
            filtered_kernels.append(kernel)

        # Installed kernels the repos don't offer still belong on the page.
        # Official-looking names that left the repos are EOL ("obsolete",
        # handled by compute_obsolete_kernels); anything else is a
        # third-party/self-built package or a manual install. Repositories read
        # only in part cannot tell the first two apart.
        repo_names = {k["name"] for k in filtered_kernels}
        for kernel in installed_kernels:
            if kernel["name"] in repo_names:
                continue
            if kernel.get("source") != "manual" and self.repository_errors:
                filtered_kernels.append({**kernel, "source": "unknown"})
            elif kernel.get("source") != "manual":
                if self._is_kernel_package(kernel["name"]) and not is_big_kernel(
                    kernel["name"]
                ):
                    continue  # EOL official kernel -> obsolete alert
                # Third-party/self-built, or linux-big with its repo disabled
                filtered_kernels.append({**kernel, "source": "local"})
            else:
                filtered_kernels.append(kernel)

        return sorted(filtered_kernels, key=lambda k: (k["name"], k["version"]))

    def _search_kernel_packages(self, pattern: str) -> list[KernelInfo]:
        """
        Search for kernel packages matching a pattern.

        Args:
            pattern: Regex pattern to search for.

        Returns:
            List of matching packages.
        """
        cmd = ["pacman", "-Ss", f"^{pattern}"]
        result = subprocess.run(
            cmd, capture_output=True, text=True, env=subprocess_env(), check=False
        )
        self.repository_errors = repository_read_errors(result.stderr)
        if result.returncode != 0:
            if not self.repository_errors:
                self.repository_errors = [_("No kernels found.")]
            return []

        packages = []
        for line in result.stdout.strip().split("\n"):
            if not line or line.startswith(" "):
                continue

            match = re.match(r"([^\s]+)/([^\s]+)\s+([^\s]+)", line)
            if match:
                package_name = match.group(2)
                package_version = match.group(3)

                if self._is_kernel_package(package_name):
                    packages.append(
                        {
                            "name": package_name,
                            "version": package_version,
                            "repository": match.group(1),
                        }
                    )

        return packages

    def _is_kernel_package(self, package_name: str) -> bool:
        """
        Check if a package is a true kernel package (not a module).

        Args:
            package_name: Name of the package.

        Returns:
            True if it's a kernel package, False otherwise.
        """
        is_kernel = any(
            re.match(pattern, package_name) for pattern in self.kernel_patterns
        )
        is_excluded = any(
            re.search(exclude, package_name) for exclude in self.excluded_patterns
        )
        return is_kernel and not is_excluded

    def _add_kernel_flags(self, kernel: KernelInfo) -> None:
        """
        Add flags to identify kernel types (RT, LTS, etc.)

        Args:
            kernel: Kernel dictionary to update with flags.
        """
        kernel_name = kernel["name"]

        # RT flag
        if "-rt" in kernel_name:
            kernel["rt"] = True

        # LTS flag
        if "-lts" in kernel_name:
            kernel["lts"] = True
        elif "xanmod" not in kernel_name and re.match(r"^linux\d+$", kernel_name):
            version_match = re.match(r"^linux(\d+)$", kernel_name)
            if version_match and version_match.group(1) in self.lts_versions:
                kernel["lts"] = True

        # XanMod flag
        if "xanmod" in kernel_name:
            kernel["xanmod"] = True

        # CachyOS flag
        if any(re.match(p, kernel_name) for p in CACHYOS_PATTERNS):
            kernel["cachyos"] = True

        # BigLinux kernel (big-kernel)
        if is_big_kernel(kernel_name):
            kernel["big"] = True

        # Optimized build flags
        match = re.search(r"-x64v(\d)", kernel_name)
        if match:
            kernel["optimized"] = True
            kernel["opt_level"] = match.group(1)

    def get_modules_for_remove(self, kernel_name: str) -> list[str]:
        """Public entry point: list installed module packages of *kernel_name*.

        Equivalent to :meth:`_get_installed_kernel_modules`.
        """
        return self._get_installed_kernel_modules(kernel_name)

    def _get_kernel_modules(self, kernel_name: str) -> list[str]:
        """
        Detect modules installed on the running kernel and return equivalent
        module packages for the target kernel.

        This detects packages like nvidia, virtualbox-host-modules, headers, etc.
        that are installed for the current running kernel and maps them to the
        target kernel name, keeping the same version suffixes (e.g. nvidia-550xx).

        Args:
            kernel_name: Name of the target kernel (e.g. "linux619").

        Returns:
            List of module package names to install with the target kernel.
        """
        running_kernel = self.get_running_kernel_package()
        if not running_kernel:
            self._logger.warning(
                "Could not detect running kernel, falling back to headers only"
            )
            return [f"{kernel_name}-headers"]

        self._logger.info(f"Detecting modules from running kernel: {running_kernel}")

        # Installed module packages of the running kernel
        # (e.g. linux618-headers, linux618-nvidia-550xx)
        modules = []
        for pkg_name in self._kernel_module_packages(running_kernel):
            suffix = pkg_name[len(running_kernel) :]  # "-headers", "-nvidia-550xx"
            target_module = f"{kernel_name}{suffix}"
            modules.append(target_module)
            self._logger.debug(f"Detected module: {pkg_name} -> {target_module}")

        # Always ensure headers are included
        headers_pkg = f"{kernel_name}-headers"
        if headers_pkg not in modules:
            modules.insert(0, headers_pkg)

        # Verify which modules exist in the repositories (single query)
        verified_modules = self._filter_existing_in_repos(modules, kernel_name)

        if not verified_modules:
            # Only include headers if they actually exist in repos
            if self._package_available_in_repos(headers_pkg):
                verified_modules = [headers_pkg]
            else:
                self._logger.warning(
                    "No modules found in repos for %s (not even headers)", kernel_name
                )
                verified_modules = []

        self._logger.info(f"Modules to install for {kernel_name}: {verified_modules}")
        return verified_modules

    def _filter_existing_in_repos(
        self, packages: list[str], kernel_name: str
    ) -> list[str]:
        """Return only packages that exist in the repositories.

        Uses a single ``pacman -Ssq ^<kernel>-`` call to fetch all available
        modules for the target kernel, then filters the requested list.
        """
        if not packages:
            return []
        cmd = ["pacman", "-Ssq", f"^{kernel_name}-"]
        result = subprocess.run(
            cmd, capture_output=True, text=True, env=subprocess_env(), check=False
        )
        self.repository_errors = repository_read_errors(result.stderr)
        if result.returncode != 0:
            # Kernel has no modules at all — only the base package may exist
            return []
        available = set(result.stdout.strip().splitlines())
        return [p for p in packages if p in available]

    def _package_available_in_repos(self, package_name: str) -> bool:
        """Check if a single package exists in the repositories."""
        cmd = ["pacman", "-Ssq", f"^{package_name}$"]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return (
            result.returncode == 0
            and package_name in result.stdout.strip().splitlines()
        )

    @staticmethod
    def compute_obsolete_kernels(
        installed: list[KernelInfo],
        available: list[KernelInfo],
        running_pkg: str,
    ) -> list[KernelInfo]:
        """Return the subset of *installed* kernels no longer in *available*.

        Pure function — takes pre-fetched lists so callers that already have
        them (e.g. the main window) don't trigger duplicate pacman queries.
        The running kernel is never flagged as obsolete even if its package
        is missing from the repos (removing it would soft-brick the system).
        When the repositories could not all be read, *available* still lists
        the installed kernels (get_available_kernels); an empty one is a failed
        query. Neither tells that a kernel left them.
        """
        if not available:
            return []
        available_names = {k["name"] for k in available}
        obsolete: list[KernelInfo] = []
        for kernel in installed:
            name = kernel["name"]
            if name == running_pkg:
                continue
            # Not from the repos is not the same as end-of-life: third-party
            # and manual kernels are listed with their origin instead.
            # BigCommunity's own: a series that left the repositories is
            # still flagged (as Manjaro's linuxNN), the pre-split linux-big not.
            if kernel.get("source") in ("local", "manual") or name == BIG_KERNEL:
                continue
            if name not in available_names:
                kernel = {**kernel, "obsolete": True}
                obsolete.append(kernel)
        return obsolete

    def install_kernel(
        self,
        kernel: KernelInfo,
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
        packages: list[str] | None = None,
    ) -> None:
        """
        Install a kernel and its associated modules through Pamac.

        Args:
            kernel: The kernel to install (dict with at least "name").
            status_callback: Callback function for status updates.
            output_callback: Callback function for command output.
            complete_callback: Callback function for completion notification.
            packages: Pre-computed package list. When provided, skips module detection.
        """
        kernel_name = kernel["name"]
        if packages is None:
            modules = self._get_kernel_modules(kernel_name)
            packages = [kernel_name] + modules

        self._logger.info(f"Installing kernel: {kernel_name}")
        self.run_pamac_installer(
            packages,
            status_callback=status_callback,
            output_callback=output_callback,
            complete_callback=complete_callback,
        )

    def _get_installed_kernel_modules(self, kernel_name: str) -> list[str]:
        """Return modules of *kernel_name* that are currently installed.

        Unlike ``_get_kernel_modules`` this does NOT verify packages against
        the repos (``pacman -Si``).  It simply lists installed packages whose
        name starts with ``<kernel_name>-``.  This is much faster and is the
        right approach for *remove* operations.
        """
        return self._kernel_module_packages(kernel_name)

    def _kernel_module_packages(self, kernel_name: str) -> list[str]:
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
            for name in (
                p["name"] for p in self.package_manager.get_installed_packages()
            )
            if name.startswith(prefix)
            and not name.endswith("-meta")
            and not any(name == o or name.startswith(f"{o}-") for o in others)
        ]
        if kernel_name != "linux":
            return modules
        return [
            name
            for name in modules
            if any(
                re.match(module, name.removeprefix("linux"))
                for module in self.excluded_patterns
            )
        ]

    def plan_kernel_install(self, kernel_name: str) -> KernelInstallPlan:
        """Return the packages to install with *kernel_name*.

        BigLinux kernels and their metapackages (linux-big, linux-big-lts) get
        stricter rules (see _plan_big_kernel); another kernel is offered
        without the modules the repositories lack for it, with a warning.
        """
        if kernel_name.startswith(BIG_KERNEL):
            return self._plan_big_kernel(kernel_name)
        packages = [kernel_name] + self._get_kernel_modules(kernel_name)
        missing = self._missing_drivers(kernel_name, packages)
        if not missing:
            warning = ""
        elif self.repository_errors:
            warning = "\n".join(
                [
                    _(
                        "The kernel list is incomplete: the package repositories "
                        "could not be read."
                    ),
                    *self.repository_errors,
                ]
            )
        else:
            warning = _(
                "The repositories do not have {}. Without these drivers, which "
                "your current kernel uses, the screen or Wi-Fi may not work."
            ).format(", ".join(missing))
        return KernelInstallPlan(kernel_name, packages, warning=warning)

    def _missing_drivers(self, kernel_name: str, packages: list[str]) -> list[str]:
        """The driver modules the running kernel has that *kernel_name* would
        start without: neither in *packages* nor installed, and not built by
        DKMS, which needs the kernel's headers."""
        running = self.get_running_kernel_package()
        if not running:
            return []
        installed = {p["name"] for p in self.package_manager.get_installed_packages()}
        present = installed.union(packages)
        builds = f"{kernel_name}-headers" in present
        missing = []
        for module in self._kernel_module_packages(running):
            suffix = module[len(running) :]
            if not re.fullmatch(REQUIRED_MODULE_SUFFIX_RE, suffix):
                continue
            driver = suffix[1:].removesuffix("-open")
            dkms = {f"{driver}-dkms", f"{driver}-open-dkms"}
            target = f"{kernel_name}{suffix}"
            if target not in present and not (builds and dkms & installed):
                missing.append(target)
        return missing

    def _plan_big_kernel(self, kernel_name: str) -> KernelInstallPlan:
        """A BigLinux kernel + its headers + the running kernel's modules.

        kernel_name is a series (linux-big73) or a kernel metapackage
        (linux-big, linux-big-lts), which has a metapackage per module too.
        Modules the machine depends on (NVIDIA, broadcom-wl, bbswitch) must
        exist for it, otherwise it would boot without the driver: in that case
        installation is not offered. NVIDIA modules also require the exact
        installed nvidia-utils version.
        """
        repo = fetch_repo_package_set()
        headers = f"{kernel_name}-headers"
        for pkg in (kernel_name, headers):
            if pkg not in repo:
                return KernelInstallPlan(
                    kernel_name,
                    blocked_reason=_(
                        "{} is not available in the configured repositories."
                    ).format(pkg),
                )

        packages = [kernel_name, headers]
        missing: list[str] = []
        running = self.get_running_kernel_package()
        if running and running != kernel_name:
            for module in self._kernel_module_packages(running):
                suffix = module[len(running) :]
                if suffix == "-headers":
                    continue
                target = f"{kernel_name}{suffix}"
                if target in repo:
                    packages.append(target)
                elif re.fullmatch(REQUIRED_MODULE_SUFFIX_RE, suffix):
                    missing.append(f"{module} → {target}")
        elif not running:
            self._logger.warning(
                "Running kernel unknown; %s without extra modules", kernel_name
            )

        if missing:
            return KernelInstallPlan(
                kernel_name,
                packages,
                _(
                    "Your current kernel uses driver modules that are not "
                    "available for linux-big yet:\n{}\n\nWithout them "
                    "linux-big would start without these drivers (for example "
                    "without the NVIDIA driver), so it is not offered for now."
                ).format("\n".join(missing)),
            )

        # Each module pins an exact kernel (and nvidia-utils) version. Right
        # after a new kernel is published its modules may lag behind, so let
        # pacman resolve the whole set without installing anything.
        details = self._pacman_resolve_error(packages)
        if details is not None:
            reason = _(
                "The linux-big modules for this version are still being "
                "published. Try again in a few minutes."
            )
            if details:
                reason += "\n\n" + _("pacman reported:") + "\n" + details
            return KernelInstallPlan(kernel_name, packages, reason)
        return KernelInstallPlan(kernel_name, packages)

    @staticmethod
    def _pacman_resolve_error(packages: list[str]) -> str | None:
        """Dry-run ``pacman -Sp`` on *packages*.

        Returns None when pacman can resolve the transaction, otherwise the
        relevant lines of its error output ("" if there were none). Nothing
        is installed and no root is needed.
        """
        cmd = ["pacman", "-Sp", "--print-format", "%n %v", *packages]
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=30,
                stdin=subprocess.DEVNULL,
                env=subprocess_env(),
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return str(exc)
        if result.returncode == 0:
            return None
        lines = [
            line.strip()
            for line in (result.stderr + "\n" + result.stdout).splitlines()
            if line.strip().startswith(("error:", "::"))
        ]
        return "\n".join(lines[:6])

    def remove_kernels(
        self,
        kernels: list[KernelInfo],
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
        packages: list[str] | None = None,
    ) -> None:
        """
        Remove kernels and their modules in one Pamac transaction, off the
        calling thread: finding their modules and the running kernel asks
        pacman.

        Args:
            kernels: The kernels to remove (dicts with at least "name").
            status_callback: Callback function for status updates.
            output_callback: Callback function for command output.
            complete_callback: Callback function for completion notification.
            packages: Pre-computed package list. When provided, skips module detection.
        """
        self._thread_launcher(
            self._remove_kernels,
            (kernels, packages, status_callback, output_callback, complete_callback),
        )

    def _remove_kernels(
        self,
        kernels: list[KernelInfo],
        packages: list[str] | None,
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
    ) -> None:
        if packages is None:
            packages = [
                package
                for kernel in kernels
                for package in (
                    kernel["name"],
                    *self._get_installed_kernel_modules(kernel["name"]),
                )
            ]

        # Checked here, where Pamac is opened, and not only by the callers: the
        # kernel page and the bulk removal of obsolete kernels both end up
        # here (the command line checks it in kernel_cli before Pamac).
        running = self.running_kernel_in(packages)
        if running:
            self._logger.warning("Refusing to remove %s", running)
            self._output(output_callback, running.refusal)
            if complete_callback:
                complete_callback(False)
            return

        if not packages:
            self._output(output_callback, "No packages to remove.")
            if complete_callback:
                complete_callback(True)
            return

        self._logger.info("Removing kernels: %s", [k["name"] for k in kernels])
        self._pamac_transaction(
            [], packages, [], status_callback, output_callback, complete_callback
        )
