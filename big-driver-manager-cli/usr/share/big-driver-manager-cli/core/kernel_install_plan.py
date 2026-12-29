"""What installing a kernel brings with it, or why it must not be offered."""

from dataclasses import dataclass, field

from core import kernel_names, pacman
from core.i18n import _
from core.kernels import Kernels
from core.logging_config import get_logger

_logger = get_logger("KernelInstallPlan")


@dataclass(frozen=True)
class KernelInstallPlan:
    kernel: str
    packages: list[str] = field(default_factory=list)
    blocked_reason: str = ""
    # What the person must know before agreeing.
    warning: str = ""

    @property
    def allowed(self) -> bool:
        return not self.blocked_reason


def plan_kernel_install(kernels: Kernels, name: str) -> KernelInstallPlan:
    """*name*, its headers and the modules the running kernel has (NVIDIA,
    VirtualBox...).

    BigLinux kernels and their metapackages (linux-big, linux-big-lts) are not
    offered without the drivers the computer needs; another kernel is, with a
    warning.
    """
    offered = kernels.offered_packages()
    running = kernels.get_running_kernel_package()
    modules = []
    if not running:
        _logger.warning("Running kernel unknown: %s without its modules", name)
    elif running != name:
        # linux618-nvidia-550xx is wanted as linux619-nvidia-550xx.
        modules = [
            module.removeprefix(running)
            for module in kernels.installed_modules(running)
            if module != f"{running}-headers"
        ]
    if name.startswith(kernel_names.BIG_KERNEL):
        return _plan_big_kernel(kernels, name, modules, offered)

    packages = [name]
    packages += [
        f"{name}{suffix}"
        for suffix in ("-headers", *modules)
        if f"{name}{suffix}" in offered
    ]
    missing = _missing_drivers(name, modules, packages, kernels.packages.installed())
    warning = ""
    if missing:
        warning = _incomplete_list(kernels) or _(
            "The repositories do not have {}. Without these drivers, which "
            "your current kernel uses, the screen or Wi-Fi may not work."
        ).format(", ".join(missing))
    return KernelInstallPlan(name, packages, warning=warning)


def _missing_drivers(
    name: str, modules: list[str], packages: list[str], installed: dict[str, str]
) -> list[str]:
    """The drivers among *modules* that *name* would start without: neither in
    *packages* nor installed, and not built by DKMS, which needs the kernel's
    headers."""
    present = {*installed, *packages}
    builds = f"{name}-headers" in present
    missing = []
    for suffix in modules:
        if not kernel_names.is_needed_module(suffix) or f"{name}{suffix}" in present:
            continue
        driver = suffix[1:].removesuffix("-open")
        dkms = {f"{driver}-dkms", f"{driver}-open-dkms"}
        if not (builds and dkms & installed.keys()):
            missing.append(f"{name}{suffix}")
    return missing


def _incomplete_list(kernels: Kernels) -> str:
    """Why the repositories were read only in part, "" when they were not."""
    if not kernels.repository_errors:
        return ""
    return "\n".join(
        [
            _(
                "The kernel list is incomplete: the package repositories "
                "could not be read."
            ),
            *kernels.repository_errors,
        ]
    )


def _plan_big_kernel(
    kernels: Kernels,
    name: str,
    modules: list[str],
    offered: dict[str, pacman.RepositoryPackage],
) -> KernelInstallPlan:
    """*name* is a series (linux-big73) or a kernel metapackage (linux-big,
    linux-big-lts), which has a metapackage per module too."""
    packages = [name, f"{name}-headers"]
    for package in packages:
        if package not in offered:
            return KernelInstallPlan(
                name,
                blocked_reason=_incomplete_list(kernels)
                or _("{} is not available in the configured repositories.").format(
                    package
                ),
            )

    missing = []
    for suffix in modules:
        if f"{name}{suffix}" in offered:
            packages.append(f"{name}{suffix}")
        elif kernel_names.is_needed_module(suffix):
            missing.append(f"{name}{suffix}")
    if missing:
        return KernelInstallPlan(
            name,
            packages,
            _(
                "Your current kernel uses driver modules that are not "
                "available for linux-big yet:\n{}\n\nWithout them "
                "linux-big would start without these drivers (for example "
                "without the NVIDIA driver), so it is not offered for now."
            ).format("\n".join(missing)),
        )

    # Each module needs an exact kernel version, and the NVIDIA ones an exact
    # nvidia-utils. Right after a new kernel is published its modules may lag
    # behind, so pacman resolves the whole set without installing anything.
    details = pacman.install_error(packages)
    if details is None:
        return KernelInstallPlan(name, packages)
    reason = _(
        "The linux-big modules for this version are still being "
        "published. Try again in a few minutes."
    )
    if details:
        reason += "\n\n" + _("pacman reported:") + "\n" + details
    return KernelInstallPlan(name, packages, reason)
