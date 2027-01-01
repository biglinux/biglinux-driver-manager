"""What each kind of kernel is good for, and which kinds a kernel is of."""

import re
from dataclasses import dataclass

from core.kernels import KernelInfo

from ui.i18n import _


@dataclass(frozen=True)
class KernelKind:
    summary: str
    description: str
    badge: str
    badge_style: str
    row_icon: str = ""


TESTING = KernelKind(
    _("Release candidate for testing, may be unstable"),
    _(
        "A preview of the next kernel version, published for testing. "
        "It can have bugs that the final version fixes; keep a stable "
        "kernel installed to boot into."
    ),
    # Translators: a kind of kernel
    _("Testing"),
    "warning",
)
LTS = KernelKind(
    _("Stable, long-term support"),
    _(
        "Receives security updates for years. "
        "Best choice for most users: reliable and well-tested."
    ),
    "LTS",
    "success",
    "icon_kernel_row_lts.svg",
)
REAL_TIME = KernelKind(
    _("Low-latency, real-time"),
    _(
        "Designed for audio/video production and tasks needing precise timing. "
        "May be incompatible with some drivers (e.g. NVIDIA). "
        "Only recommended for advanced users."
    ),
    "RT",
    "warning",
    "icon_kernel_row_rt.svg",
)
XANMOD = KernelKind(
    _("Gaming & performance optimized"),
    _(
        "Tuned for faster gaming and a more responsive desktop. "
        "Great for daily use if you want extra performance."
    ),
    "XanMod",
    "purple",
    "icon_kernel_row_xanmod.svg",
)
CACHYOS = KernelKind(
    _("Performance optimized by CachyOS"),
    _(
        "EEVDF scheduler with LTO, AutoFDO and Propeller optimizations. "
        "Excellent for gaming and desktop responsiveness."
    ),
    "CachyOS",
    "purple",
    "icon_kernel_row_xanmod.svg",
)
BIGLINUX = KernelKind(
    _(
        "BigLinux kernel (big-kernel), optimized for gaming and general "
        "use (BORE, Clang ThinLTO, Intel fixes)"
    ),
    _(
        "Official kernel.org kernel with Manjaro's configuration and "
        "patches, plus the BORE scheduler, Clang + ThinLTO build and "
        "fixes for recent Intel GPUs (Arrow Lake / Meteor Lake)."
    ),
    "BigLinux",
    "accent",
    "icon_kernel_row_xanmod.svg",
)
LOCAL = KernelKind(
    _("Package from outside the official repositories"),
    _(
        "Installed from a package that the enabled repositories don't "
        "provide (community or self-built). It is updated by whoever "
        "provides the package, not by system updates."
    ),
    # Translators: a kind of kernel
    _("Local"),
    "accent",
)
MANUAL = KernelKind(
    _("Installed manually, outside the package manager"),
    _(
        "This kernel was not installed by a package, so it can't be "
        "updated or removed here. Manage it the same way it was installed."
    ),
    # Translators: a kind of kernel
    _("Manual"),
    "warning",
)


@dataclass(frozen=True)
class KernelGroup:
    """The kernels offered under one title."""

    title: str
    description: str
    icon: str
    edge: str


_BIGLINUX_GROUP = KernelGroup(
    "BigLinux",
    _(
        "The BigLinux kernel (big-kernel), optimized for gaming and general "
        "use (BORE, Clang ThinLTO, Intel fixes). It is installed alongside "
        "your current kernel."
    ),
    "icon_kernel_xanmod.svg",
    "edge-purple",
)
_LTS_GROUP = KernelGroup(
    _("LTS: Long Term Support (Recommended)"),
    _(
        "Recommended for most users. These kernels receive "
        "security updates for years and are thoroughly tested."
    ),
    "icon_kernel_lts.svg",
    "edge-green",
)
_STANDARD_GROUP = KernelGroup(
    # Translators: a group of kernels
    _("Standard"),
    _(
        "Always up to date with the latest features and hardware support. "
        "Good if you need the newest drivers."
    ),
    "icon_kernel_standard.svg",
    "edge-blue",
)
_XANMOD_GROUP = KernelGroup(
    _("XanMod (Performance)"),
    _(
        "Tuned for gaming and desktop responsiveness. "
        "A good option for daily use with extra performance."
    ),
    "icon_kernel_xanmod.svg",
    "edge-purple",
)
REAL_TIME_GROUP = KernelGroup(
    _("Real-Time (Advanced)"),
    _(
        "Built for audio/video production needing precise timing. "
        "May be incompatible with some drivers (e.g. NVIDIA). "
        "Only for advanced users."
    ),
    "icon_kernel_rt.svg",
    "edge-yellow",
)
_TESTING_GROUP = KernelGroup(
    _("Testing (Release Candidates)"),
    _(
        "Previews of the next kernel version, for testing. "
        "Not recommended for daily use."
    ),
    "icon_kernel_standard.svg",
    "edge-orange",
)

# In the order they are shown.
GROUPS = (
    _BIGLINUX_GROUP,
    _LTS_GROUP,
    _STANDARD_GROUP,
    _XANMOD_GROUP,
    REAL_TIME_GROUP,
    _TESTING_GROUP,
)


def shown_version(kernel: KernelInfo) -> str:
    """The version a kernel's row shows: the one installed, when it is."""
    return kernel.get("installed_version", kernel["version"])


def kernel_kinds(kernel: KernelInfo) -> list[KernelKind]:
    source = kernel.get("source")
    # A release candidate (7.4.0rc2-3, 6.19-rc1): the next version, before release.
    testing = re.search(r"rc\d", shown_version(kernel)) is not None
    return [
        kind
        for kind, applies in (
            (TESTING, testing),
            (LTS, kernel.get("lts")),
            (REAL_TIME, kernel.get("rt")),
            (XANMOD, kernel.get("xanmod")),
            (CACHYOS, kernel.get("cachyos")),
            (BIGLINUX, kernel.get("big")),
            (LOCAL, source == "local"),
            (MANUAL, source == "manual"),
        )
        if applies
    ]


def kernel_group(kernel: KernelInfo) -> KernelGroup:
    """A kernel of several kinds goes with the one that matters most to the
    choice: a release candidate is one before anything else."""
    kinds = kernel_kinds(kernel)
    return next(
        (
            group
            for kind, group in (
                (TESTING, _TESTING_GROUP),
                (BIGLINUX, _BIGLINUX_GROUP),
                (REAL_TIME, REAL_TIME_GROUP),
                (XANMOD, _XANMOD_GROUP),
                (LTS, _LTS_GROUP),
            )
            if kind in kinds
        ),
        _STANDARD_GROUP,
    )


def version_order(kernel: KernelInfo) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", kernel["version"])[:4]]
