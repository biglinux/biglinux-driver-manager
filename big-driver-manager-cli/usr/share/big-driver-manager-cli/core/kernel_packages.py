"""The kernels this system has installed, as /usr/lib/modules and pacman show
them."""

from collections.abc import Mapping
from pathlib import Path

from core.pacman import RepositoryPackage

# Every kernel package of Arch and Manjaro installs <release>/vmlinuz here, and
# beside it a "pkgbase" file with the package's name.
MODULES_DIR = Path("/usr/lib/modules")


def scan_module_kernels(base: Path = MODULES_DIR) -> list[dict[str, str | None]]:
    """The release ("kver") and package ("pkgbase", None without one) of every
    kernel in *base*. A directory without a ``vmlinuz`` is a leftover, such as
    an old ``build`` link."""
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


def installed_kernels(root: Path = Path("/")) -> list[str]:
    """The package of every installed kernel: ["linux-big73", "linux618"]."""
    names = []
    for kernel in scan_module_kernels(root / "usr" / "lib" / "modules"):
        if kernel["pkgbase"] and kernel["pkgbase"] not in names:
            names.append(kernel["pkgbase"])
    return names


# The BigLinux kernel metapackages (big-kernel): each follows one series, and
# its module metapackages move with it, so the series it brings next gets the
# module in the same update.
KERNEL_METAPACKAGES = ("linux-big", "linux-big-lts")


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
