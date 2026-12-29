"""core.kernel_packages: the kernels in /usr/lib/modules and their metapackages."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core import kernel_packages
from core.pacman import RepositoryPackage


class TestKernelPackages(unittest.TestCase):
    def test_installed_kernels_from_pkgbase(self):
        with TemporaryDirectory() as t:
            modules = Path(t) / "usr/lib/modules"
            for kver, pkgbase in (
                ("7.2.11-2-big", "linux-big"),
                ("6.18.55-1-MANJARO", "linux618"),
                ("7.0.14-x64v3-xanmod1-1", "linux-xanmod"),
                ("6.18.37-x64v3-xanmod1-2-lts", "linux-xanmod-lts"),
                ("7.2.4-1-MANJARO-COMM", "linux72-comm"),
                ("6.9.0-custom", ""),  # hand-built: no package owns it
                ("old", None),
            ):
                (modules / kver).mkdir(parents=True)
                if pkgbase is not None:
                    (modules / kver / "vmlinuz").write_text("")
                if pkgbase:
                    (modules / kver / "pkgbase").write_text(pkgbase + "\n")
            self.assertEqual(
                sorted(kernel_packages.installed_kernels(Path(t))),
                [
                    "linux-big",
                    "linux-xanmod",
                    "linux-xanmod-lts",
                    "linux618",
                    "linux72-comm",
                ],
            )

    def test_kernel_metapackage_only_at_the_installed_release(self):
        installed = {"linux-big": "1:7.3-2", "linux-big-lts": "7.3-1"}
        offered = {
            "linux-big": RepositoryPackage("1:7.4-1", "community"),
            "linux-big-lts": RepositoryPackage("7.3-1", "community"),
        }
        self.assertEqual(
            kernel_packages.kernel_metapackages_in_step(installed, offered),
            ["linux-big-lts"],
        )
        self.assertEqual(kernel_packages.kernel_metapackages_in_step({}, offered), [])
