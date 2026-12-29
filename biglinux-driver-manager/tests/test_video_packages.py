"""Which packages serve each graphics card.

Oracles: intel-media-driver is "VAAPI for Broadwell+ iGPUs" and
libva-intel-driver covers the older Intel GPUs (pacman -Si descriptions);
libva-nvidia-driver, cuda and opencl-nvidia need the proprietary driver."""

import unittest

from core import mesa_variants
from core.graphics_cards import GraphicsCard
from ui.video_packages import (
    PURPOSES,
    VARIANT_ICONS,
    VARIANT_TEXTS,
    VideoSetup,
    visible_variants,
)

AMD = GraphicsCard("amd", "Radeon 780M", "amdgpu")
NVIDIA = GraphicsCard("nvidia", "GeForce GTX 1660 Ti", "nvidia")
NVIDIA_DRIVER = ("mesa", "nvidia-utils")
# A card of each Intel generation.
INTEL = {
    generation: GraphicsCard("intel", name, "i915")
    for generation, name in (
        (6, "2nd Generation Core Processor Family Integrated Graphics Controller"),
        (7, "Xeon E3-1200 v3/4th Gen Core Processor Integrated Graphics Controller"),
        (9, "HD Graphics 620"),
        (12, "Iris Xe Graphics"),
        (None, "Unknown Graphics Controller"),
    )
}


def recommended(cards, installed=("mesa",), offered=None) -> set[str]:
    missing, _installed = VideoSetup.of(cards, installed, offered).recommended()
    return {package.name for package in missing}


class TestRecommended(unittest.TestCase):
    def test_each_intel_generation_gets_its_drivers(self):
        # Mesa's Vulkan drivers start at Gen 7 (hasvk: Ivy Bridge to Broadwell;
        # anv: Skylake on); compute-runtime supports Gen 12 on and moved Gen 8
        # to 11 to legacy packages (intel/compute-runtime README).
        old, media = "libva-intel-driver", "intel-media-driver"
        vulkan, compute = "vulkan-intel", "intel-compute-runtime"
        every = {old, media, vulkan, compute}
        for generations, expected in (
            ((6,), {old}),
            ((7,), {old, vulkan}),
            ((9,), {media, vulkan}),
            ((12,), {media, vulkan, compute}),
            # Haswell graphics beside an Arc card: each needs its own.
            ((7, 12), every),
            # A card of unknown generation: no rule may hide what it needs.
            ((None,), every),
            ((9, None), every),
        ):
            with self.subTest(generations):
                found = recommended([INTEL[generation] for generation in generations])
                self.assertEqual(found & every, expected)

    def test_opencl_matches_the_installed_branch(self):
        for branch in ("", "-580xx", "-470xx"):
            found = recommended([NVIDIA], ("mesa", f"nvidia{branch}-utils"))
            with self.subTest(branch=branch):
                self.assertEqual(
                    {name for name in found if name.startswith("opencl-nvidia")},
                    {f"opencl-nvidia{branch}"},
                )

    def test_proprietary_packages_need_their_driver(self):
        proprietary = {"opencl-nvidia", "libva-nvidia-driver"}
        self.assertLessEqual(proprietary, recommended([NVIDIA], NVIDIA_DRIVER))
        nouveau = recommended([NVIDIA])
        self.assertEqual(nouveau & proprietary, set())
        self.assertIn("vulkan-nouveau", nouveau)

    def test_cuda_toolkit_is_for_developers(self):
        # libcuda ships with nvidia-utils; cuda is the toolkit (pacman -Si cuda).
        self.assertNotIn("cuda", recommended([NVIDIA], NVIDIA_DRIVER))
        setup = VideoSetup.of([NVIDIA], NVIDIA_DRIVER, None)
        self.assertIn(
            "cuda", {p.name for u in PURPOSES for p in u.packages if setup.needs(p)}
        )

    def test_only_what_the_repositories_have(self):
        # lib32-* without multilib.
        self.assertEqual(
            recommended([AMD], offered={"vulkan-radeon"}), {"vulkan-radeon"}
        )

    def test_mesa_brings_the_vaapi_drivers(self):
        # Mesa 24.2 and later carries the VA-API drivers itself.
        self.assertNotIn("libva-mesa-driver", recommended([AMD]))


class TestVariants(unittest.TestCase):
    def listed(self, installed, offered) -> set[str]:
        setup = VideoSetup.of([AMD], installed, offered)
        return {variant["id"] for variant in visible_variants(setup)}

    def test_lists_variant_in_use_and_offers(self):
        for installed, offered, expected in (
            ({"mesa"}, {"mesa", "mesa-amber", "mesa-big"}, {"stable", "amber", "big"}),
            ({"mesa"}, {"mesa", "mesa-tkg-stable"}, {"stable", "tkg-stable"}),
            ({"mesa-tkg-git"}, {"mesa"}, {"stable", "tkg-git"}),
        ):
            with self.subTest(offered=offered):
                self.assertEqual(self.listed(installed, offered), expected)
        # With the repositories unread nothing is ruled out.
        self.assertEqual(
            len(self.listed({"mesa"}, None)), len(mesa_variants.variants())
        )

    def test_every_variant_is_described(self):
        ids = {variant["id"] for variant in mesa_variants.variants()}
        self.assertEqual(ids, VARIANT_TEXTS.keys())
        self.assertEqual(ids, VARIANT_ICONS.keys())
