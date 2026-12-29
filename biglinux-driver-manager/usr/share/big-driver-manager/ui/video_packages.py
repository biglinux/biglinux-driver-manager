"""The packages that serve each graphics card, and which of them this
computer needs."""

from collections.abc import Collection, Iterable
from dataclasses import dataclass

from core import mesa_variants, nvidia_branches
from core.graphics_cards import GraphicsCard, intel_generation

from ui.i18n import _, pgettext

_AMD = frozenset({"amd"})
_INTEL = frozenset({"intel"})
_NVIDIA = frozenset({"nvidia"})

_VULKAN = "icon_row_vulkan.svg"
_OPENGL = "icon_row_opengl.svg"
_VIDEO = "icon_row_video.svg"
_COMPUTE = "icon_row_compute.svg"


@dataclass(frozen=True)
class VideoPackage:
    name: str
    description: str
    vendors: frozenset[str]
    icon: str
    recommended: bool = True


@dataclass(frozen=True)
class Purpose:
    """What a group of packages lets the graphics card do."""

    title: str
    description: str
    icon: str
    edge: str
    packages: tuple[VideoPackage, ...]


PURPOSES = (
    Purpose(
        _("Gaming & 3D Graphics"),
        _(
            "Vulkan and OpenGL libraries essential for games, "
            "Steam, Wine/Proton and 3D applications."
        ),
        "bkm-vulkan",
        "edge-blue",
        (
            VideoPackage(
                "vulkan-radeon", _("Vulkan for AMD Radeon GPUs"), _AMD, _VULKAN
            ),
            VideoPackage(
                "lib32-vulkan-radeon",
                _("32-bit Vulkan (AMD): needed by Steam, Wine/Proton and older games"),
                _AMD,
                _VULKAN,
            ),
            VideoPackage("vulkan-intel", _("Vulkan for Intel GPUs"), _INTEL, _VULKAN),
            VideoPackage(
                "lib32-vulkan-intel",
                _(
                    "32-bit Vulkan (Intel): needed by Steam, "
                    "Wine/Proton and older games"
                ),
                _INTEL,
                _VULKAN,
            ),
            VideoPackage(
                "vulkan-nouveau",
                _(
                    "Open-source Vulkan for NVIDIA (Nouveau): "
                    "no proprietary driver needed"
                ),
                _NVIDIA,
                _VULKAN,
            ),
            VideoPackage(
                "lib32-mesa",
                _("32-bit OpenGL: needed by Steam, Wine/Proton and older 32-bit games"),
                _AMD | _INTEL | _NVIDIA,
                _OPENGL,
            ),
        ),
    ),
    Purpose(
        _("Video Playback"),
        _(
            "Hardware-accelerated video decoding (VAAPI/VDPAU). "
            "Makes videos, streaming and video calls smoother "
            "while reducing CPU and power usage."
        ),
        "bkm-video-decode",
        "edge-green",
        (
            VideoPackage(
                "libva-nvidia-driver",
                _("VAAPI for NVIDIA proprietary driver"),
                _NVIDIA,
                _VIDEO,
            ),
            VideoPackage(
                "intel-media-driver",
                _("VAAPI for Intel (Broadwell / Gen 8 and newer)"),
                _INTEL,
                _VIDEO,
            ),
            VideoPackage(
                "libva-intel-driver",
                _("VAAPI for older Intel (Haswell to Coffee Lake / Gen 4–9)"),
                _INTEL,
                _VIDEO,
            ),
            VideoPackage(
                "libva-mesa-driver",
                _("VAAPI for AMD and NVIDIA open-source (Nouveau)"),
                _AMD | _NVIDIA,
                _VIDEO,
            ),
            VideoPackage(
                "mesa-vdpau",
                _(
                    "VDPAU for AMD/NVIDIA open-source: legacy API being "
                    "replaced by VAAPI and Vulkan. Probably not needed."
                ),
                _AMD | _NVIDIA,
                _VIDEO,
                recommended=False,
            ),
        ),
    ),
    Purpose(
        _("GPU Compute (AI / ML)"),
        _(
            "Your graphics card can do more than display images: "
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
        "bkm-compute",
        "edge-yellow",
        (
            VideoPackage(
                "opencl-nvidia",
                _("OpenCL for NVIDIA: Blender, GIMP, Darktable"),
                _NVIDIA,
                _COMPUTE,
            ),
            VideoPackage(
                "opencl-mesa",
                _("OpenCL for AMD: Blender, GIMP, Darktable"),
                _AMD,
                _COMPUTE,
            ),
            VideoPackage(
                "intel-compute-runtime",
                _("OpenCL for Intel: Blender, GIMP, Darktable"),
                _INTEL,
                _COMPUTE,
            ),
        ),
    ),
    Purpose(
        pgettext("software development", "Development"),
        _(
            "Tools for people who write programs. Running programs "
            "that use the GPU does not need them: the NVIDIA driver "
            "already includes CUDA support."
        ),
        "bkm-mesa-development",
        "",
        (
            VideoPackage(
                "cuda",
                _(
                    "NVIDIA CUDA Toolkit: compiler and libraries "
                    "to develop CUDA programs (large download)"
                ),
                _NVIDIA,
                _COMPUTE,
                recommended=False,
            ),
        ),
    ),
)

# What each Mesa variant already carries. mesa-big's packages
# (vulkan-intel-big and the others) provide these names, so pacman answers for
# them: as extras they would offer a removal that mesa-big refuses.
_TKG_PACKAGES = frozenset(
    {
        "vulkan-intel",
        "vulkan-radeon",
        "vulkan-nouveau",
        "libva-mesa-driver",
        "mesa-vdpau",
        "opencl-mesa",
        "vulkan-swrast",
    }
)
_BIG_PACKAGES = frozenset(
    {
        "vulkan-intel",
        "vulkan-radeon",
        "vulkan-nouveau",
        "vulkan-virtio",
        "vulkan-mesa-layers",
        "vulkan-mesa-implicit-layers",
        "libva-mesa-driver",
    }
)
_VARIANT_PACKAGES = {
    "stable": frozenset({"libva-mesa-driver"}),
    "big": _BIG_PACKAGES | {f"lib32-{name}" for name in _BIG_PACKAGES} | {"lib32-mesa"},
    "tkg-stable": _TKG_PACKAGES,
    "tkg-git": _TKG_PACKAGES,
}

_NEEDS_NVIDIA_DRIVER = frozenset({"libva-nvidia-driver", "cuda", "opencl-nvidia"})


def _intel_generations(cards: Iterable[GraphicsCard]) -> frozenset[int]:
    """The generations of the Intel cards; none when one of them is unknown, as
    a rule for the others could hide what that one needs."""
    found = {intel_generation(c.device) for c in cards if c.vendor == "intel"}
    return frozenset() if 0 in found else frozenset(found)


@dataclass(frozen=True)
class VideoSetup:
    """The facts that decide which packages serve this computer."""

    vendors: frozenset[str]
    intel_generations: frozenset[int]
    # The NVIDIA card runs the proprietary driver, not Nouveau.
    nvidia_driver: bool
    mesa_variant: str
    installed: Collection[str]
    # What the repositories have, None when they were not read whole.
    offered: Collection[str] | None

    @classmethod
    def of(
        cls,
        cards: Iterable[GraphicsCard],
        installed: Collection[str],
        offered: Collection[str] | None,
    ) -> "VideoSetup":
        return cls(
            frozenset(card.vendor for card in cards),
            _intel_generations(cards),
            nvidia_branches.installed_branch(installed) is not None,
            mesa_variants.active(installed),
            installed,
            offered,
        )

    def includes(self, name: str) -> bool:
        """The Mesa variant in use carries the package."""
        return name in _VARIANT_PACKAGES.get(self.mesa_variant, ())

    def offers(self, name: str) -> bool:
        return self.offered is None or name in self.offered

    def needs(self, package: VideoPackage) -> bool:
        """*package* serves a graphics card with the driver it runs. Where two
        Intel cards differ, serving one of them is enough."""
        name, intel = package.name, self.intel_generations
        if not package.vendors & self.vendors:
            return False
        if name in _NEEDS_NVIDIA_DRIVER:
            return self.nvidia_driver
        if name == "vulkan-nouveau":
            return not self.nvidia_driver
        if name in ("mesa-vdpau", "libva-mesa-driver"):
            return "amd" in self.vendors or not self.nvidia_driver
        if intel and name == "intel-media-driver":
            return max(intel) >= 8
        if intel and name == "libva-intel-driver":
            return min(intel) < 8
        # Mesa's Intel Vulkan drivers start at Gen 7 (hasvk to Broadwell, anv
        # from Skylake); compute-runtime moved Gen 8 to 11 to legacy packages.
        if intel and name in ("vulkan-intel", "lib32-vulkan-intel"):
            return max(intel) >= 7
        if intel and name == "intel-compute-runtime":
            return max(intel) >= 12
        return True

    def recommended(self) -> tuple[list[VideoPackage], list[VideoPackage]]:
        """The packages worth having beyond the Mesa variant: those that can be
        installed, and those that are."""
        worth = [
            package
            for purpose in PURPOSES
            for package in purpose.packages
            if package.recommended
            and self.needs(package)
            and not self.includes(package.name)
        ]
        return (
            [p for p in worth if p.name not in self.installed and self.offers(p.name)],
            [p for p in worth if p.name in self.installed],
        )


# The name and the description of each Mesa variant.
VARIANT_TEXTS = {
    "stable": (
        _("Stable"),
        _(
            "Officially tested by the Mesa team. The safest and most "
            "reliable choice for everyday use, gaming, and video playback."
        ),
    ),
    "big": (
        _("BigLinux"),
        _(
            "The latest official Mesa release, built by BigLinux "
            "with its own LLVM. New drivers sooner than the regular "
            "release, without extra patches."
        ),
    ),
    "tkg-stable": (
        _("Performance"),
        _(
            "Modified version with gaming optimizations for extra "
            "performance. Reliable for most users but may rarely "
            "cause instabilities."
        ),
    ),
    "tkg-git": (
        _("Development"),
        _(
            "Built from the very latest source code with cutting-edge "
            "features. Offers the best gaming performance but is the "
            "least tested: only for advanced users."
        ),
    ),
    "amber": (
        _("Legacy"),
        _(
            "For very old graphics cards that only support OpenGL 2.1 "
            "or earlier. Only install this if newer Mesa versions "
            "don't work with your hardware."
        ),
    ),
}

VARIANT_ICONS = {
    "stable": "icon_mesa_row_stable.svg",
    "big": "icon_mesa_row_performance.svg",
    "tkg-stable": "icon_mesa_row_performance.svg",
    "tkg-git": "icon_mesa_row_development.svg",
    "amber": "icon_mesa_row_legacy.svg",
}


def visible_variants(setup: VideoSetup) -> list[dict]:
    """The Mesa variants worth offering: the one in use, and those the
    repositories have (mesa-big, for one, is only in BigCommunity's)."""
    return [
        variant
        for variant in mesa_variants.variants()
        if variant["id"] == setup.mesa_variant
        or setup.offers(variant["detect_package"])
    ]
