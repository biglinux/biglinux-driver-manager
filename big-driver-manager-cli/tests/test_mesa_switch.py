"""Mesa variant switch: Pamac installs the variant and decides the rest.

On 2026-10-24 switching to mesa-tkg removed the whole Plasma desktop: the
old flow ran ``pacman -Rnc --noconfirm mesa ...`` and -c is --cascade, which
removes every package that depends on mesa (363 on a Plasma install). The
switch now asks Pamac to install the variant's packages and never asks for a
removal: Pamac shows what they replace and asks before anything changes.
"""

import argparse
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from core import mesa_cli, mesa_variants, pamac, privileged, term
from core.mesa_variants import plan_switch

TKG = {
    "id": "tkg-stable",
    "name": "Tkg-Stable",
    "packages": ["mesa-tkg-stable", "lib32-mesa-tkg-stable"],
    "conflicts": [
        "mesa",
        "lib32-mesa",
        "vulkan-intel",
        "vulkan-mesa-implicit-layers",
        "mesa-amber",
    ],
}

INSTALLED = {"mesa", "lib32-mesa", "vulkan-intel", "kwin", "plasma-desktop"}
WITHOUT_LIB32 = {p for p in INSTALLED if not p.startswith("lib32-")}
BOTH = {"mesa-tkg-stable", "lib32-mesa-tkg-stable"}


class TestPlan(unittest.TestCase):
    def test_the_variant_packages_go_to_pamac(self):
        plan = plan_switch(TKG, INSTALLED, BOTH)
        self.assertEqual(plan.install, ["mesa-tkg-stable", "lib32-mesa-tkg-stable"])
        self.assertEqual(plan.skipped, [])

    def test_missing_lib32_is_skipped_without_32_bit_mesa(self):
        plan = plan_switch(TKG, WITHOUT_LIB32, {"mesa-tkg-stable"})
        self.assertEqual(plan.install, ["mesa-tkg-stable"])
        self.assertEqual(plan.skipped, ["lib32-mesa-tkg-stable"])

    def test_stable_takes_back_every_big_package(self):
        # Back to Manjaro's mesa: every split package of mesa-big has a
        # namesake in the plan, which it conflicts with, so Pamac replaces all.
        stable = mesa_variants.find("stable")
        big = mesa_variants.find("big")
        installed = set(big["packages"]) | {"kwin", "linux-big"}
        plan = plan_switch(stable, installed, set(stable["packages"]))
        for package in big["packages"]:
            self.assertIn(package.removesuffix("-big"), plan.install, package)
        # The kernel's meta package is no Mesa package to take back.
        self.assertNotIn("linux", plan.install)

    def test_tkg_replaces_big_packages_on_its_own(self):
        tkg = mesa_variants.find("tkg-stable")
        big = mesa_variants.find("big")
        plan = plan_switch(tkg, set(big["packages"]), set(tkg["packages"]))
        self.assertEqual(plan.install, tkg["packages"])

    def test_pamac_decides_missing_packages(self):
        # 32-bit Mesa installed: the switch keeps it in step, and Pamac
        # reports a package the repositories lack.
        plan = plan_switch(TKG, INSTALLED, {"mesa-tkg-stable"})
        self.assertEqual(plan.install, ["mesa-tkg-stable", "lib32-mesa-tkg-stable"])
        plan = plan_switch(TKG, INSTALLED, set())
        self.assertEqual(plan.install, ["mesa-tkg-stable", "lib32-mesa-tkg-stable"])

    def test_big_without_multilib_skips_the_32_bit_package(self):
        big = mesa_variants.find("big")
        plan = plan_switch(big, WITHOUT_LIB32, {"mesa-big"})
        # Every split package: the 64-bit ones go to Pamac, the 32-bit ones
        # are skipped on a system without 32-bit Mesa whose repositories lack them.
        self.assertEqual(
            plan.install, [p for p in big["packages"] if not p.startswith("lib32-")]
        )
        self.assertEqual(
            plan.skipped, [p for p in big["packages"] if p.startswith("lib32-")]
        )


class TestDriversJson(unittest.TestCase):
    def test_variant_in_use(self):
        for installed, active in (
            ({"mesa"}, "stable"),
            ({"mesa-tkg-stable", "lib32-mesa-tkg-stable"}, "tkg-stable"),
            ({"linux"}, "stable"),
        ):
            with self.subTest(installed=sorted(installed)):
                marked = mesa_variants.with_active(installed)
                self.assertEqual([d["id"] for d in marked if d["active"]], [active])

    def test_tkg_variants_bring_their_32_bit_package(self):
        drivers = {d["id"]: d for d in mesa_variants.variants()}
        for variant in ("tkg-stable", "tkg-git"):
            with self.subTest(variant=variant):
                packages = drivers[variant]["packages"]
                self.assertIn("lib32-mesa-" + variant, packages)

    def test_big_brings_every_split_package(self):
        drivers = {d["id"]: d for d in mesa_variants.variants()}
        # mesa-big's split packages, 64- and 32-bit, as its PKGBUILD names them.
        parts = ["mesa-big"] + [
            f"vulkan-{part}-big"
            for part in (
                "intel",
                "nouveau",
                "radeon",
                "swrast",
                "virtio",
                "mesa-implicit-layers",
                "mesa-layers",
            )
        ]
        expected = parts + ["lib32-" + p for p in parts]
        self.assertEqual(sorted(drivers["big"]["packages"]), sorted(expected))

    def test_every_variant_conflicts_with_the_32_bit_packages_of_the_others(self):
        drivers = {d["id"]: d for d in mesa_variants.variants()}
        for variant, driver in drivers.items():
            for other, other_driver in drivers.items():
                if other == variant:
                    continue
                for package in other_driver["packages"]:
                    if (
                        package.startswith(("mesa", "lib32-mesa"))
                        and package not in (driver["packages"])
                    ):
                        if package == "mesa-utils":
                            continue
                        with self.subTest(variant=variant, package=package):
                            self.assertIn(package, driver["conflicts"])

    def test_tools_are_not_conflicts(self):
        # mesa-utils (glxinfo) works with every variant; removing it took
        # its dependents with it.
        for driver in mesa_variants.variants():
            with self.subTest(driver=driver["id"]):
                self.assertNotIn("mesa-utils", driver["conflicts"])


class TestCli(unittest.TestCase):
    def _run(self, pamac_code=0, active="tkg-stable", **kw):
        base = {"mesa_action": "apply", "variant": "tkg-stable", "yes": True}
        base.update(kw)
        plan = plan_switch(TKG, INSTALLED, BOTH)
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(mesa_variants, "plan_switch_here", return_value=plan),
            patch.object(mesa_variants, "active", return_value=active),
            patch.object(pamac, "run", return_value=pamac_code) as pamac_run,
            patch.object(privileged, "elevate") as elevate,
            patch.object(privileged, "is_root", return_value=False),
            patch.object(mesa_cli.pacman, "installed_versions", return_value={}),
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            code = mesa_cli.run(argparse.Namespace(**base))
        elevate.assert_not_called()
        return code, pamac_run, out.getvalue() + err.getvalue()

    def test_apply_installs_only_the_variant(self):
        code, pamac_run, _output = self._run()
        self.assertEqual(code, term.EXIT_OK)
        pamac_run.assert_called_once_with(
            ["install", "mesa-tkg-stable", "lib32-mesa-tkg-stable"]
        )

    def test_pamac_failure_is_reported(self):
        code, _pamac, output = self._run(pamac_code=1)
        self.assertEqual(code, term.EXIT_FAILED)
        self.assertIn("exit code 1", output)

    def test_other_variant_afterwards_fails(self):
        code, _pamac, _output = self._run(active="stable")
        self.assertEqual(code, term.EXIT_FAILED)

    def test_without_terminal_or_yes_nothing_runs(self):
        with patch("sys.stdin.isatty", return_value=False):
            code, pamac_run, _output = self._run(yes=False)
        self.assertEqual(code, term.EXIT_FAILED)
        pamac_run.assert_not_called()

    def test_unknown_variant_is_a_usage_error(self):
        code, pamac_run, output = self._run(variant="nope")
        self.assertEqual(code, term.EXIT_USAGE)
        pamac_run.assert_not_called()
        self.assertIn("nope", output)

    def test_plan_json(self):
        with (
            patch.object(
                mesa_variants,
                "plan_switch_here",
                return_value=plan_switch(TKG, WITHOUT_LIB32, {"mesa-tkg-stable"}),
            ),
            redirect_stdout(io.StringIO()) as printed,
        ):
            code = mesa_cli.run(
                argparse.Namespace(mesa_action="plan", variant="tkg-stable", json=True)
            )
        self.assertEqual(code, term.EXIT_OK)
        data = json.loads(printed.getvalue())
        self.assertEqual(data["install"], ["mesa-tkg-stable"])
        self.assertEqual(data["skipped"], ["lib32-mesa-tkg-stable"])


if __name__ == "__main__":
    unittest.main()
