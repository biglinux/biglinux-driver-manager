"""
Mesa / Video driver data definitions and utility functions.

Extracted from mesa_page.py to keep the UI module focused on presentation.
"""

import os
import re

from core.package_manager import PackageManager
from utils.i18n import _, pgettext

# Human-readable names and descriptions for Mesa driver variants
_MESA_HUMAN_NAMES: dict[str, dict[str, str]] = {}

# Short notes for specific video drivers (shown in subtitle)
_DRIVER_NOTES: dict[str, str] = {}

# GPU-specific optional packages grouped by vendor
_GPU_PACKAGES: dict[str, list[dict[str, str]]] = {}

# Packages grouped by *purpose* (not vendor).
_PURPOSE_SECTIONS: list[dict] = []


def _init_driver_notes() -> None:
    """Lazily populate _DRIVER_NOTES (needs gettext)."""
    if _DRIVER_NOTES:
        return
    _DRIVER_NOTES.update(
        {
            # NVIDIA standalone drivers
            "video-nvidia": _(
                "Latest NVIDIA driver — best performance and newest features"
            ),
            "video-nvidia-575xx": _(
                "NVIDIA 575 series — use if the latest driver causes issues"
            ),
            "video-nvidia-570xx": _(
                "NVIDIA 570 series — use if the latest driver causes issues"
            ),
            # Hybrid (laptop with two GPUs: Intel + NVIDIA)
            "video-hybrid-intel-nvidia-prime": _(
                "For Intel + NVIDIA laptops — switches between GPUs to save battery"
            ),
            "video-hybrid-intel-nvidia-575xx-prime": _(
                "For Intel + NVIDIA laptops — NVIDIA 575 series"
            ),
            "video-hybrid-intel-nvidia-570xx-prime": _(
                "For Intel + NVIDIA laptops — NVIDIA 570 series"
            ),
            "video-hybrid-intel-nvidia-470xx-prime": _(
                "For Intel + NVIDIA laptops — NVIDIA 470 (legacy, no Wayland)"
            ),
            "video-hybrid-intel-nvidia-390xx-bumblebee": _(
                "For Intel + NVIDIA laptops — NVIDIA 390 (very old GPUs only)"
            ),
            # Hybrid (laptop with two GPUs: AMD + NVIDIA)
            "video-hybrid-amd-nvidia-prime": _(
                "For AMD + NVIDIA laptops — switches between GPUs to save battery"
            ),
            "video-hybrid-amd-nvidia-575xx-prime": _(
                "For AMD + NVIDIA laptops — NVIDIA 575 series"
            ),
            "video-hybrid-amd-nvidia-570xx-prime": _(
                "For AMD + NVIDIA laptops — NVIDIA 570 series"
            ),
            "video-hybrid-amd-nvidia-470xx-prime": _(
                "For AMD + NVIDIA laptops — NVIDIA 470 (legacy, no Wayland)"
            ),
            # Virtual machine
            "video-virtualmachine": _(
                "Optimized display for virtual machines (VirtualBox, VMware, QEMU/KVM)"
            ),
        }
    )


def _init_purpose_sections() -> None:
    """Lazily populate _PURPOSE_SECTIONS (needs gettext)."""
    if _PURPOSE_SECTIONS:
        return
    _PURPOSE_SECTIONS.extend(
        [
            {
                "id": "gaming",
                "title": _("Gaming & 3D Graphics"),
                "icon": "bkm-vulkan",
                "desc": _(
                    "Vulkan and OpenGL libraries essential for games, "
                    "Steam, Wine/Proton and 3D applications."
                ),
                "packages": [
                    {
                        "name": "vulkan-radeon",
                        "short": _("Vulkan for AMD Radeon GPUs"),
                        "vendors": {"amd"},
                        "cat": "Vulkan",
                    },
                    {
                        "name": "lib32-vulkan-radeon",
                        "short": _(
                            "32-bit Vulkan (AMD) — needed by Steam, "
                            "Wine/Proton and older games"
                        ),
                        "vendors": {"amd"},
                        "cat": "Vulkan",
                    },
                    {
                        "name": "vulkan-intel",
                        "short": _("Vulkan for Intel GPUs"),
                        "vendors": {"intel"},
                        "cat": "Vulkan",
                    },
                    {
                        "name": "lib32-vulkan-intel",
                        "short": _(
                            "32-bit Vulkan (Intel) — needed by Steam, "
                            "Wine/Proton and older games"
                        ),
                        "vendors": {"intel"},
                        "cat": "Vulkan",
                    },
                    {
                        "name": "vulkan-nouveau",
                        "short": _(
                            "Open-source Vulkan for NVIDIA (Nouveau) — "
                            "no proprietary driver needed"
                        ),
                        "vendors": {"nvidia"},
                        "cat": "Vulkan",
                    },
                    {
                        "name": "lib32-mesa",
                        "short": _(
                            "32-bit OpenGL — needed by Steam, Wine/Proton "
                            "and older 32-bit games"
                        ),
                        "vendors": {"amd", "intel", "nvidia"},
                        "cat": "OpenGL",
                    },
                ],
            },
            {
                "id": "video",
                "title": _("Video Playback"),
                "icon": "bkm-video-decode",
                "desc": _(
                    "Hardware-accelerated video decoding (VAAPI/VDPAU). "
                    "Makes videos, streaming and video calls smoother "
                    "while reducing CPU and power usage."
                ),
                "packages": [
                    {
                        "name": "libva-nvidia-driver",
                        "short": _("VAAPI for NVIDIA proprietary driver"),
                        "vendors": {"nvidia"},
                        "cat": "VAAPI",
                    },
                    {
                        "name": "intel-media-driver",
                        "short": _("VAAPI for Intel (Broadwell / Gen 8 and newer)"),
                        "vendors": {"intel"},
                        "cat": "VAAPI",
                    },
                    {
                        "name": "libva-intel-driver",
                        "short": _(
                            "VAAPI for older Intel (Haswell to Coffee Lake / Gen 4–9)"
                        ),
                        "vendors": {"intel"},
                        "cat": "VAAPI",
                    },
                    {
                        "name": "libva-mesa-driver",
                        "short": _("VAAPI for AMD and NVIDIA open-source (Nouveau)"),
                        "vendors": {"amd", "nvidia"},
                        "cat": "VAAPI",
                    },
                    {
                        "name": "mesa-vdpau",
                        "short": _(
                            "VDPAU for AMD/NVIDIA open-source — legacy API being "
                            "replaced by VAAPI and Vulkan. Probably not needed."
                        ),
                        "vendors": {"amd", "nvidia"},
                        "cat": "VDPAU",
                        "recommend": False,
                    },
                ],
            },
            {
                "id": "compute",
                "title": _("GPU Compute (AI / ML)"),
                "icon": "bkm-compute",
                "desc": _(
                    "Your graphics card can do more than display images — "
                    "it can also help with heavy processing tasks. "
                    "These libraries allow programs to use the GPU for "
                    "things like artificial intelligence, video editing, "
                    "3D rendering, image processing and scientific simulations. "
                    "Examples: running local AI assistants (Ollama, LocalAI), "
                    "transcribing audio with Whisper, rendering 3D scenes "
                    "in Blender, applying filters in GIMP or Darktable, "
                    "generating images with Stable Diffusion, "
                    "and running physics simulations."
                ),
                "packages": [
                    {
                        "name": "opencl-nvidia",
                        "short": _("OpenCL for NVIDIA — Blender, GIMP, Darktable"),
                        "vendors": {"nvidia"},
                        "cat": "Compute",
                    },
                    {
                        "name": "opencl-mesa",
                        "short": _("OpenCL for AMD — Blender, GIMP, Darktable"),
                        "vendors": {"amd"},
                        "cat": "Compute",
                    },
                    {
                        "name": "intel-compute-runtime",
                        "short": _("OpenCL for Intel — Blender, GIMP, Darktable"),
                        "vendors": {"intel"},
                        "cat": "Compute",
                    },
                ],
            },
            {
                "id": "development",
                "title": pgettext("software development", "Development"),
                "icon": "bkm-mesa-development",
                "desc": _(
                    "Tools for people who write programs. Running programs "
                    "that use the GPU does not need them: the NVIDIA driver "
                    "already includes CUDA support."
                ),
                "packages": [
                    {
                        "name": "cuda",
                        "short": _(
                            "NVIDIA CUDA Toolkit: compiler and libraries "
                            "to develop CUDA programs (large download)"
                        ),
                        "vendors": {"nvidia"},
                        "cat": "Compute",
                        "recommend": False,
                    },
                ],
            },
        ]
    )


# Packages bundled (provided) by each Mesa variant.
_MESA_BUNDLED: dict[str, frozenset[str]] = {
    "stable": frozenset({"libva-mesa-driver"}),
    # mesa-big's packages (vulkan-intel-big and the others) carry these and
    # provide their names: pacman -Q answers for them, so without this they
    # would look like extras and offer a Remove that mesa-big, which depends
    # on them, refuses.
    "big": frozenset(
        {
            "vulkan-intel",
            "vulkan-radeon",
            "vulkan-nouveau",
            "vulkan-virtio",
            "vulkan-mesa-layers",
            "vulkan-mesa-implicit-layers",
            "libva-mesa-driver",
            "lib32-mesa",
            "lib32-vulkan-intel",
            "lib32-vulkan-radeon",
            "lib32-vulkan-nouveau",
            "lib32-vulkan-virtio",
            "lib32-vulkan-mesa-layers",
            "lib32-vulkan-mesa-implicit-layers",
            "lib32-libva-mesa-driver",
        }
    ),
    "tkg-stable": frozenset(
        {
            "vulkan-intel",
            "vulkan-radeon",
            "vulkan-nouveau",
            "libva-mesa-driver",
            "mesa-vdpau",
            "opencl-mesa",
            "vulkan-swrast",
        }
    ),
    "tkg-git": frozenset(
        {
            "vulkan-intel",
            "vulkan-radeon",
            "vulkan-nouveau",
            "libva-mesa-driver",
            "mesa-vdpau",
            "opencl-mesa",
            "vulkan-swrast",
        }
    ),
}


def _init_mesa_names() -> None:
    """Lazy init so gettext is ready."""
    if _MESA_HUMAN_NAMES:
        return
    _MESA_HUMAN_NAMES.update(
        {
            "stable": {
                "title": _("Stable"),
                "desc": _(
                    "Officially tested by the Mesa team. The safest and most "
                    "reliable choice for everyday use, gaming, and video playback."
                ),
                "badge": _("Recommended"),
                "badge_color": "success",
            },
            "big": {
                "title": _("BigLinux"),
                "desc": _(
                    "The latest official Mesa release, built by BigLinux "
                    "with its own LLVM. New drivers sooner than the regular "
                    "release, without extra patches."
                ),
                "badge": _("New"),
                "badge_color": "accent",
            },
            "tkg-stable": {
                "title": _("Performance"),
                "desc": _(
                    "Modified version with gaming optimizations for extra "
                    "performance. Reliable for most users but may rarely "
                    "cause instabilities."
                ),
                "badge": _("Performance"),
                "badge_color": "accent",
            },
            "tkg-git": {
                "title": _("Development"),
                "desc": _(
                    "Built from the very latest source code with cutting-edge "
                    "features. Offers the best gaming performance but is the "
                    "least tested — only for advanced users."
                ),
                "badge": "DEV",
                "badge_color": "danger",
            },
            "amber": {
                "title": _("Legacy"),
                "desc": _(
                    "For very old graphics cards that only support OpenGL 2.1 "
                    "or earlier. Only install this if newer Mesa versions "
                    "don't work with your hardware."
                ),
                "badge": _("Legacy"),
                "badge_color": "warning",
            },
        }
    )


# Illustration-style SVG icons directory
_ICONS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "assets",
    "illustrations",
)

# Row-level SVG icons for Mesa variants
_MESA_ROW_ICONS: dict[str, str] = {
    "amber": "icon_mesa_row_legacy.svg",
    "stable": "icon_mesa_row_stable.svg",
    "big": "icon_mesa_row_performance.svg",
    "tkg-stable": "icon_mesa_row_performance.svg",
    "tkg-git": "icon_mesa_row_development.svg",
}

# Row-level SVG icons for GPU package categories
_CAT_ROW_ICONS: dict[str, str] = {
    "Vulkan": "icon_row_vulkan.svg",
    "VAAPI": "icon_row_video.svg",
    "VDPAU": "icon_row_video.svg",
    "OpenGL": "icon_row_opengl.svg",
    "Compute": "icon_row_compute.svg",
}


def _visible_mesa_variants(
    drivers: list[dict], repo_set: set[str] | None
) -> list[dict]:
    """The Mesa variants worth offering: installed, or in the repositories.

    A variant whose package no enabled repository has (mesa-tkg where no
    repository carries it, mesa-big outside BigCommunity) cannot be
    installed, so it is not listed; the installed one always is, so it can
    still be switched away from. With the repository list unknown (None),
    every variant is listed.
    """
    if repo_set is None:
        return list(drivers)
    return [
        d
        for d in drivers
        if d.get("active")
        or d.get("detect_package", (d.get("packages") or [""])[0]) in repo_set
    ]


# Packages that work only with the NVIDIA proprietary driver
_NVIDIA_PROPRIETARY_ONLY = frozenset({"libva-nvidia-driver", "cuda", "opencl-nvidia"})


# lspci names of the first Core generations carry no model number
_CORE_GENERATION_RE = re.compile(r"\b(\d)(?:st|nd|rd|th) gen(?:eration)? core\b")
_CORE_GENERATION_TO_GPU = {2: 6, 3: 7, 4: 7, 5: 8}


def _intel_gen_from_name(gpu_name: str) -> int:
    """Estimate the Intel GPU generation from its lspci name.

    6 = Sandy Bridge, 7 = Ivy Bridge / Haswell, 8 = Broadwell,
    9 = Skylake / Kaby Lake / Coffee Lake, 11 = Ice Lake,
    12 = Tiger Lake and newer, Xe and Arc. 0 when unrecognized.
    """
    low = gpu_name.lower()

    m = _CORE_GENERATION_RE.search(low)
    if m:
        return _CORE_GENERATION_TO_GPU.get(int(m.group(1)), 0)

    # Arc discrete GPUs and Xe branding (a word: "Xeon" is not Xe)
    if "arc " in low or re.search(r"\bxe\b", low):
        return 12

    # UHD Graphics 7xx → Alder Lake / Raptor Lake (Gen 12)
    m = re.search(r"uhd\s+graphics\s+(\d+)", low)
    if m:
        num = int(m.group(1))
        if num >= 700:
            return 12
        # UHD 6xx → Coffee Lake / Comet Lake (Gen 9.5)
        return 9

    # Iris Pro 5200 is Haswell, 6200 Broadwell, 580 Skylake
    m = re.search(r"iris pro(?: graphics)?\s+p?(\d+)", low)
    if m:
        num = int(m.group(1))
        if num >= 6000:
            return 8
        if num >= 5000:
            return 7
        return 9

    # Iris Plus, and an Iris Pro named without its model number
    if "iris plus" in low or "iris pro" in low:
        # Iris Plus G1/G4/G7 → Ice Lake (Gen 11)
        if re.search(r"iris plus\s+g[147]", low):
            return 11
        # Iris Plus 6xx → Kaby Lake / Coffee Lake (Gen 9.5)
        m2 = re.search(r"iris plus\s+(\d+)", low)
        if m2:
            num = int(m2.group(1))
            if num >= 640:
                return 9
            return 8
        return 9

    # HD Graphics with a number
    m = re.search(r"hd\s+graphics\s+(\d+)", low)
    if m:
        num = int(m.group(1))
        if num >= 5300:
            return 8  # Broadwell
        if num >= 4000:
            return 7  # Haswell / Ivy Bridge
        if num >= 2000:
            return 6  # Sandy Bridge
        # 3-digit low (510, 530, 610, 630) = Skylake+ Gen 9
        if 500 <= num <= 699:
            return 9
        return 6

    return 0


def _intel_generations(gpu_info: dict | None) -> frozenset[int]:
    """The generations of the Intel GPUs detected; none when one of them is
    unknown, as a rule for the others could hide what that one needs."""
    gens = [
        gpu["intel_gen"]
        for gpu in (gpu_info or {}).get("gpus", [])
        if "intel_gen" in gpu
    ]
    return frozenset() if 0 in gens else frozenset(gens)


def _package_applies(
    pkg: dict,
    gpu_vendors: set[str],
    nvidia_proprietary: bool,
    intel_gens: frozenset[int],
) -> bool:
    """True when *pkg* serves a detected GPU with the driver it runs.

    No *intel_gens* means no generation is known: no generation rule applies.
    A package that serves one of them applies, as two Intel GPUs can differ.
    """
    name = pkg["name"]
    if not pkg["vendors"] & gpu_vendors:
        return False
    if name in _NVIDIA_PROPRIETARY_ONLY:
        return nvidia_proprietary
    if name == "vulkan-nouveau":
        return not nvidia_proprietary
    if name in ("mesa-vdpau", "libva-mesa-driver"):
        return "amd" in gpu_vendors or (
            "nvidia" in gpu_vendors and not nvidia_proprietary
        )
    if intel_gens and name == "intel-media-driver":
        return max(intel_gens) >= 8
    if intel_gens and name == "libva-intel-driver":
        return min(intel_gens) < 8
    # Mesa's Intel Vulkan drivers start at Gen 7 (hasvk to Broadwell, anv
    # from Skylake); compute-runtime moved Gen 8 to 11 to legacy packages.
    if intel_gens and name in ("vulkan-intel", "lib32-vulkan-intel"):
        return max(intel_gens) >= 7
    if intel_gens and name == "intel-compute-runtime":
        return max(intel_gens) >= 12
    return True


def _section_packages(
    section: dict,
    gpu_vendors: set[str],
    nvidia_proprietary: bool,
    intel_gens: frozenset[int],
    show_all: bool,
) -> list[dict]:
    """The packages of a purpose section the Video page lists."""
    if show_all:
        return list(section["packages"])
    return [
        pkg
        for pkg in section["packages"]
        if _package_applies(pkg, gpu_vendors, nvidia_proprietary, intel_gens)
    ]


def _get_recommendations(
    gpu_vendors: set[str],
    pkg_manager: PackageManager,
    active_mesa: str,
    has_nvidia_proprietary: bool,
    *,
    intel_gens: frozenset[int],
    installed_set: set[str] | None = None,
    available_set: set[str] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Return (missing, installed) recommended packages for detected GPUs.

    Each item: {"name": str, "short": str, "section": str, "cat": str}.
    The Video page lists the same packages (_section_packages).

    When *installed_set* is provided it is used directly, avoiding
    subprocess calls via *pkg_manager* (safe for the UI thread).
    When *available_set* is provided, missing packages that the enabled
    repositories don't offer (e.g. lib32-* without multilib) are skipped
    instead of being recommended and then failing to install.
    """
    _init_purpose_sections()
    bundled = _MESA_BUNDLED.get(active_mesa or "stable", frozenset())
    missing: list[dict] = []
    installed: list[dict] = []

    def _is_installed(name: str) -> bool:
        if installed_set is not None:
            return name in installed_set
        return pkg_manager.is_package_installed(name)

    for section in _PURPOSE_SECTIONS:
        for pkg in section["packages"]:
            if not pkg.get("recommend", True):
                continue
            if not _package_applies(
                pkg, gpu_vendors, has_nvidia_proprietary, intel_gens
            ):
                continue
            name = pkg["name"]
            if name in bundled:
                continue
            entry = {
                "name": name,
                "short": pkg.get("short", ""),
                "section": section["title"],
                "cat": pkg.get("cat", ""),
            }
            if _is_installed(name):
                installed.append(entry)
            elif not available_set or name in available_set:
                missing.append(entry)

    return missing, installed
