"""The kernels this system has installed, as /usr/lib/modules and pacman show
them."""

from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple

from core.pacman import RepositoryPackage

# Every kernel package of Arch and Manjaro installs <release>/vmlinuz here, and
# beside it a "pkgbase" file with the package's name.
MODULES_DIR = Path("/usr/lib/modules")


class ModulesDirectory(NamedTuple):
    release: str
    package: str | None  # None for a kernel installed outside pacman


def scan_module_kernels(base: Path = MODULES_DIR) -> list[ModulesDirectory]:
    """Every kernel in *base*. A directory without a ``vmlinuz`` is a leftover,
    such as an old ``build`` link."""
    kernels: list[ModulesDirectory] = []
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return kernels
    for entry in entries:
        if not (entry / "vmlinuz").exists():
            continue
        try:
            package = (entry / "pkgbase").read_text(encoding="utf-8").strip() or None
        except OSError:
            package = None
        kernels.append(ModulesDirectory(entry.name, package))
    return kernels


def installed_kernels(root: Path = Path("/")) -> list[str]:
    """The package of every installed kernel: ["linux-big73", "linux618"]."""
    names = []
    for kernel in scan_module_kernels(root / "usr" / "lib" / "modules"):
        if kernel.package and kernel.package not in names:
            names.append(kernel.package)
    return names


# The kernel metapackages of BigLinux (big-kernel) and Manjaro: each follows one
# series, and its module metapackages move with it, so the series it brings next
# gets the module in the same update.
BIG_METAPACKAGES = ("linux-big", "linux-big-lts")
KERNEL_METAPACKAGES = (*BIG_METAPACKAGES, "linux-meta", "linux-lts-meta")


def module_package(kernel: str, module: str) -> str:
    """The package of *module* for a kernel or metapackage: linux73-nvidia, and
    linux-nvidia-meta for linux-meta."""
    stem = kernel.removesuffix("-meta")
    return f"{stem}-{module}{kernel[len(stem) :]}"


def kernel_metapackages_in_step(
    installed: Mapping[str, str], offered: Mapping[str, RepositoryPackage]
) -> list[str]:
    """Installed kernel metapackages at the release the repositories offer.

    A module metapackage needs its kernel metapackage at its own release: with
    the repositories ahead, installing one would move the kernel metapackage,
    and the kernel, ahead of the system's update (keep-series adds it later).
    """
    return [
        meta
        for meta in KERNEL_METAPACKAGES
        if meta in installed
        and meta in offered
        and installed[meta] == offered[meta].version
    ]
