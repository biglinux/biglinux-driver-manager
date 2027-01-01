"""The kernels installed and offered, the running one, and what installing one
brings."""

import argparse
import io
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from core import kernel_cli, kernel_names, pacman, pamac, pamac_window
from core.kernel_install_plan import plan_kernel_install
from core.kernel_packages import scan_module_kernels
from core.kernels import Kernels, RunningKernel
from core.operation import Operation
from package_fakes import package_lists


class TestKernelDetectionByModules(unittest.TestCase):
    """Kernels are found through /usr/lib/modules, not only by name.

    Mirrors a real system: linux618 from the repos, linux71-comm and
    linux72-comm self-built (not in the repos), plus an empty leftover dir.
    """

    def _modules(self, base: Path, kver: str, pkgbase: str | None, vmlinuz=True):
        d = base / kver
        d.mkdir(parents=True)
        if vmlinuz:
            (d / "vmlinuz").write_text("")
        if pkgbase:
            (d / "pkgbase").write_text(pkgbase + "\n")

    def _manager(self, base: Path, installed: dict[str, str], repo: list[str]):
        km = Kernels(package_lists(installed, repo))
        km._modules_dir = base
        km.lts_series = ["618", "612"]
        return km

    def _real_system(self, tmp: Path, running: str = "7.2.4-1-MANJARO-COMM"):
        self._modules(tmp, "6.18.12-1-MANJARO", None, vmlinuz=False)  # leftover
        self._modules(tmp, "6.18.50-1-MANJARO", "linux618")
        self._modules(tmp, "7.1.8-1-MANJARO-COMM", "linux71-comm")
        self._modules(tmp, "7.2.4-1-MANJARO-COMM", "linux72-comm")
        installed = {
            "linux618": "6.18.50-1",
            "linux71-comm": "7.1.8-1",
            "linux72-comm": "7.2.4-1",
        }
        km = self._manager(tmp, installed, ["linux618", "linux612", "linux73"])
        km.get_running_kernel = lambda: running
        return km

    def test_scan_skips_leftover_dirs(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._real_system(tmp)
            kvers = [e.release for e in scan_module_kernels(tmp)]
        self.assertNotIn("6.18.12-1-MANJARO", kvers)
        self.assertEqual(len(kvers), 3)

    def test_unusual_kernel_names_are_installed(self):
        with TemporaryDirectory() as t:
            km = self._real_system(Path(t))
            names = {k["name"] for k in km.get_installed_kernels()}
        self.assertEqual(names, {"linux618", "linux71-comm", "linux72-comm"})

    def test_running_kernel_comes_from_pkgbase(self):
        with TemporaryDirectory() as t:
            km = self._real_system(Path(t))
            self.assertEqual(km.get_running_kernel_package(), "linux72-comm")

    def test_kernels_from_elsewhere_are_local(self):
        with TemporaryDirectory() as t:
            kernels = {k["name"]: k for k in self._real_system(Path(t)).get_kernels()}
        self.assertEqual(kernels["linux71-comm"]["source"], "local")
        self.assertEqual(kernels["linux72-comm"]["source"], "local")
        self.assertNotIn("source", kernels["linux618"])
        self.assertFalse([k for k in kernels.values() if k.get("obsolete")])

    def test_installed_kernel_keeps_its_version(self):
        with TemporaryDirectory() as t:
            available = self._real_system(Path(t)).get_kernels()
        page = {k["name"]: k for k in available}
        self.assertEqual(page["linux618"]["installed_version"], "6.18.50-1")
        self.assertEqual(page["linux618"]["version"], "2-1")
        self.assertNotIn("installed_version", page["linux612"])

    def test_kernels_that_left_the_repositories(self):
        """The running one too: the person must learn it gets no updates."""
        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._modules(tmp, "5.10.200-1-MANJARO", "linux510")
            self._modules(tmp, "6.1.100-1-MANJARO", "linux61")
            km = self._manager(
                tmp,
                {"linux510": "5.10.200-1", "linux61": "6.1.100-1", "linux618": "6"},
                ["linux618"],
            )
            km.get_running_kernel = lambda: "6.1.100-1-MANJARO"
            kernels = km.get_kernels()
        self.assertEqual(
            [k["name"] for k in kernels if k.get("obsolete")], ["linux510", "linux61"]
        )

    def test_series_gone_from_enabled_repository(self):
        for offered, expected in (
            (["linux-big", "linux-big73"], {"obsolete": True}),
            (["linux618"], {"source": "local"}),
        ):
            with TemporaryDirectory() as t, self.subTest(offered=offered):
                km = self._manager(Path(t), {"linux-big72": "7.2.15-1"}, offered)
                kernels = {k["name"]: k for k in km.get_kernels()}
                self.assertLessEqual(expected.items(), kernels["linux-big72"].items())

    def test_cachyos_is_listed_only_installed(self):
        offered = ["linux-cachyos", "linux-cachyos-lts"]
        with TemporaryDirectory() as t:
            km = self._manager(Path(t), {"linux-cachyos": "7.3.1-1"}, offered)
            self.assertEqual([k["name"] for k in km.get_kernels()], ["linux-cachyos"])

    def test_manual_kernel_detected(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._modules(tmp, "6.20.0-custom", None)
            self._modules(tmp, "6.18.50-1-MANJARO", "linux618")
            km = self._manager(tmp, {"linux618": "6.18.50-1"}, ["linux618"])
            km.get_running_kernel = lambda: "6.20.0-custom"
            manual = [k for k in km.get_kernels() if k.get("source") == "manual"]
            running = km.get_running_kernel_package()
        self.assertEqual([k["name"] for k in manual], ["6.20.0-custom"])
        self.assertEqual(running, "6.20.0-custom")

    def test_stale_pkgbase_is_ignored(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._modules(tmp, "7.0.1-1-MANJARO-COMM", "linux70-comm")
            km = self._manager(tmp, {}, [])
            self.assertEqual(km.get_installed_kernels(), [])


class TestRunningKernelNeverRemoved(unittest.TestCase):
    """As mhwd-kernel: the running kernel is never removed, however it is named.

    pacman itself would remove it without a word. The check asks pacman which
    package owns /usr/lib/modules/$(uname -r)/vmlinuz, and also uses the
    name the kernel list gives the running kernel: either one is enough.
    """

    def _km(self, owner: str, running_name: str):
        km = Kernels(package_lists())
        km.get_running_kernel = lambda: "7.2.15-2-big"
        km.get_running_kernel_package = lambda: running_name
        km.running_kernel_owner = lambda: owner
        return km

    def test_owner_asked_for_running_image(self):
        km = Kernels(package_lists())
        km._modules_dir = Path("/usr/lib/modules")
        km.get_running_kernel = lambda: "7.2.15-2-big"
        with patch("core.pacman.file_owner", return_value="linux-big72") as owner:
            self.assertEqual(km.running_kernel_owner(), "linux-big72")
        owner.assert_called_once_with(Path("/usr/lib/modules/7.2.15-2-big/vmlinuz"))

    def test_either_answer_is_enough(self):
        packages = ["linux-big72", "linux-big72-headers", "linux-big72-nvidia"]
        # The name went wrong (a series the list does not know): the owner
        # still finds it.
        self.assertEqual(
            self._km("linux-big72", "").running_kernel_in(packages),
            RunningKernel("linux-big72", certain=True),
        )
        # pacman could not answer: the name still finds it.
        self.assertEqual(
            self._km("", "linux-big72").running_kernel_in(packages),
            RunningKernel("linux-big72", certain=False),
        )
        # Another kernel: nothing in the way.
        self.assertIsNone(
            self._km("linux-big73", "linux-big73").running_kernel_in(packages)
        )

    def test_removal_refused_before_pamac_opens(self):
        for owner, guess, words in (
            ("linux-big72", "", "linux-big72 is the running kernel"),
            ("", "linux-big72", "linux-big72 may be the running kernel"),
        ):
            operation = Operation(MagicMock(), MagicMock(), MagicMock())
            with (
                self.subTest(words=words),
                patch.object(pamac_window, "apply") as apply,
            ):
                self.assertFalse(
                    self._km(owner, guess).remove(
                        operation, ["linux-big72", "linux-big72-headers"]
                    )
                )
                apply.assert_not_called()
                self.assertIn(words, operation.failure)

    def test_other_kernels_are_removed(self):
        operation = Operation(MagicMock(), MagicMock(), MagicMock())
        with patch.object(pamac_window, "apply", return_value=True) as apply:
            km = self._km("linux-big73", "linux-big73")
            self.assertTrue(km.remove(operation, ["linux-big72"]))
        apply.assert_called_once_with(operation, remove=["linux-big72"])

    def test_the_command_line_refuses_it_too(self):
        km = self._km("linux-big72", "")
        km.get_installed_kernels = lambda: [
            {"name": "linux-big72", "version": "7.2.15-2", "installed": True},
            {"name": "linux-big73", "version": "7.3.1-1", "installed": True},
        ]
        km.installed_modules = lambda name: [f"{name}-headers"]
        args = argparse.Namespace(name="linux-big72", yes=True, json=False)
        err = io.StringIO()
        with (
            patch.object(kernel_cli, "Kernels", return_value=km),
            patch.object(pamac, "run") as pamac_run,
            redirect_stdout(io.StringIO()),
            redirect_stderr(err),
        ):
            code = kernel_cli._remove(args)
        self.assertNotEqual(code, 0)
        pamac_run.assert_not_called()
        self.assertIn("running kernel", err.getvalue())


class TestBigKernel(unittest.TestCase):
    """linux-big: fixed name, "-big" release suffix, strict module plan."""

    def _km(
        self,
        tmp: Path,
        installed: dict[str, str],
        modules: dict[str, str],
        offered=(),
        errors=(),
    ):
        """Kernels over a fake /usr/lib/modules ({kver: pkgbase})."""
        for kver, pkgbase in modules.items():
            d = tmp / kver
            d.mkdir(parents=True)
            (d / "vmlinuz").write_text("")
            if pkgbase:
                (d / "pkgbase").write_text(pkgbase)
        km = Kernels(package_lists(installed, offered, errors))
        km._modules_dir = tmp
        km.lts_series = ["618", "612"]
        return km

    def _nvidia_machine(self, tmp: Path, offered, driver="nvidia-open"):
        installed = {
            "linux71": "7.1.8-1",
            "linux71-headers": "7.1.8-1",
            f"linux71-{driver}": "7.1.8-1",
            "nvidia-utils": "580.95.05-1",
        }
        km = self._km(tmp, installed, {"7.1.8-1-MANJARO": "linux71"}, offered)
        km.get_running_kernel = lambda: "7.1.8-1-MANJARO"
        return km

    def test_listed_only_when_in_repos(self):
        for offered, big in (
            ({"linux-big73": "7.3.1-2", "linux612": "6.12.1-1"}, ["7.3.1-2"]),
            ({"linux612": "6.12.1-1"}, []),
        ):
            with TemporaryDirectory() as t, self.subTest(offered=list(offered)):
                available = self._km(Path(t), {}, {}, offered).get_kernels()
                self.assertEqual([k["version"] for k in available if k.get("big")], big)

    def test_running_detected_by_pkgbase_and_suffix(self):
        with TemporaryDirectory() as t:
            km = self._km(
                Path(t),
                {"linux-big": "7.2.7-2", "linux72": "7.2.7-1"},
                {"7.2.7-2-big": "linux-big", "7.2.7-1-MANJARO": "linux72"},
            )
            km.get_running_kernel = lambda: "7.2.7-2-big"
            self.assertEqual(km.get_running_kernel_package(), "linux-big")

        with TemporaryDirectory() as t:
            # No pkgbase for it: the "-big" suffix still wins over the version
            # match that would otherwise answer linux73 (same 7.3.1 version)
            km = self._km(Path(t), {"linux-big73": "7.3.1-1", "linux73": "7.3.1-1"}, {})
            km.get_running_kernel = lambda: "7.3.1-1-big"
            self.assertEqual(km.get_running_kernel_package(), "linux-big73")

    def test_two_series_side_by_side(self):
        """linux-big72 and linux-big73 installed: each answers for its own."""
        installed = {
            "linux-big": "1:7.3-1",  # the metapackage
            "linux-big72": "7.2.15-1",
            "linux-big73": "7.3.1-1",
        }
        modules = {"7.2.15-1-big": "linux-big72", "7.3.1-1-big": "linux-big73"}
        for running, package in (
            ("7.3.1-1-big", "linux-big73"),
            ("7.2.15-1-big", "linux-big72"),
        ):
            with TemporaryDirectory() as t:
                km = self._km(Path(t), installed, modules)
                km.get_running_kernel = lambda running=running: running
                self.assertEqual(km.get_running_kernel_package(), package)
                kernels = {k["name"]: k for k in km.get_installed_kernels()}
                # The metapackage is not a kernel; both series are, flagged big.
                self.assertEqual(sorted(kernels), ["linux-big72", "linux-big73"])
                self.assertTrue(all(k.get("big") for k in kernels.values()))
        with TemporaryDirectory() as t:
            # No pkgbase files: the series is told by its version.
            km = self._km(Path(t), installed, {})
            km.get_running_kernel = lambda: "7.2.15-1-big"
            self.assertEqual(km.get_running_kernel_package(), "linux-big72")

    def test_running_series_told_after_its_update(self):
        """Updated and not restarted: the running release has no directory and
        no installed version, only its series."""
        installed = {
            "linux-big72": "7.2.15-7",
            "linux-big73": "7.3.11-1",
            "linux73": "7.3.9-1",
        }
        modules = {"7.2.15-7-big": "linux-big72", "7.3.11-1-big": "linux-big73"}
        for running, package in (
            ("7.3.9-2-big", "linux-big73"),
            ("7.2.14-1-big", "linux-big72"),
            ("7.4.0-1-big", ""),
        ):
            with TemporaryDirectory() as t, self.subTest(running=running):
                km = self._km(Path(t), installed, modules)
                km.get_running_kernel = lambda running=running: running
                self.assertEqual(km.get_running_kernel_package(), package)
                with patch.object(km, "running_kernel_owner", return_value=""):
                    self.assertEqual(
                        km.running_kernel_in(["linux-big72", "linux-big73"]),
                        RunningKernel(package, certain=False) if package else None,
                    )

    # release running, installed kernels, the running one; each updated and not
    # restarted, unless its version is the release's.
    RUNNING = (
        (
            "7.3.9-1-MANJARO",
            {"linux-big73": "7.3.9-2", "linux73": "7.3.11-1"},
            "linux73",
        ),
        (
            "6.18.8-1-rt2-MANJARO",
            {"linux618": "6.18.8-1", "linux618-rt": "6.18.9_rt3-1"},
            "linux618-rt",
        ),
        (
            "7.2.8-1-comm",
            {"linux72": "7.2.8-1", "linux72-comm": "7.2.9-1"},
            "linux72-comm",
        ),
        (
            "7.3.8-zen1-1-zen",
            {"linux": "7.3.8-1", "linux-zen": "7.3.9.zen1-1"},
            "linux-zen",
        ),
        ("6.18.5-1-lts", {"linux": "7.3.9-1", "linux-lts": "6.18.6-1"}, "linux-lts"),
        ("7.3.1-1-MANJARO", {"linux73": "7.3.11-1", "linux74": "7.4.1-1"}, "linux73"),
        (
            "7.3.9-1-custom",
            {"linux-mine": "7.3.9-2", "linux618": "6.18.8-1"},
            "linux-mine",
        ),
        (
            "7.2.7-2-big",
            {"linux-big73": "7.3.1-1", "linux72": "7.2.7-1"},
            "linux-big73",
        ),
        ("7.3.9-1-MANJARO", {"linux-big73": "7.3.9-1", "linux618": "6.18.8-1"}, ""),
        ("7.3.9-1-custom", {"linux-mine": "7.3.11-1", "linux618": "6.18.8-1"}, ""),
    )

    def _updated_km(self, tmp: Path, installed: dict[str, str]):
        """Each package has the directory of its installed version, and the
        running release has none."""
        modules = {f"{version}-{name}": name for name, version in installed.items()}
        return self._km(tmp, installed, modules)

    def test_running_flavor_told_after_its_update(self):
        for running, installed, package in self.RUNNING:
            with (
                TemporaryDirectory() as t,
                self.subTest(running=running, installed=list(installed)),
            ):
                km = self._updated_km(Path(t), installed)
                km.get_running_kernel = lambda running=running: running
                self.assertEqual(km.get_running_kernel_package(), package)

    def test_guessed_running_kernel_guards_its_likes(self):
        """No directory and no owner is left: the name is a guess, and every
        kernel that could be the running one stays."""
        likes = {
            "linux-mine": "7.3.11-1",
            "linux73-foo": "7.3.11-1",
            "linux618": "6.18.8-1",
            "linux-old": "6.6.1-1",
            "linux-big73": "7.3.9-2",
        }
        for running, installed, refused in (
            ("7.3.9-1-custom", likes, {"linux-mine", "linux73-foo"}),
            (
                "7.3.9-1-custom",
                {
                    "linux-mine": "7.3.9-2",
                    "linux73": "7.3.11-1",
                    "linux618": "6.18.8-1",
                },
                {"linux-mine", "linux73"},
            ),
            (
                "7.3.8-arch1-1",
                {
                    "linux": "7.3.9.arch1-1",
                    "linux73": "7.3.11-1",
                    "linux612": "6.12.1-1",
                },
                {"linux", "linux73"},
            ),
            (
                "7.3.9-1-custom",
                {"linux-mine": "7.4.1-1", "linux-old": "6.6.1-1", "linux74": "7.4.1-1"},
                {"linux-mine"},
            ),
            (
                "7.3.9-1-MANJARO",
                {"linux73": "7.3.11-1", "linux-big73": "7.3.9-2"},
                {"linux73"},
            ),
        ):
            for package in installed:
                with (
                    TemporaryDirectory() as t,
                    self.subTest(running=running, package=package, all=[*installed]),
                ):
                    km = self._updated_km(Path(t), installed)
                    km.get_running_kernel = lambda running=running: running
                    with patch.object(km, "running_kernel_owner", return_value=""):
                        self.assertEqual(
                            km.running_kernel_in([package, f"{package}-headers"]),
                            RunningKernel(package, certain=False)
                            if package in refused
                            else None,
                        )

    def test_known_running_kernel_guards_only_itself(self):
        installed = {"linux73": "7.3.9-1", "linux-mine": "7.3.9-1"}
        modules = {"7.3.9-1-MANJARO": "linux73", "7.3.9-1-custom": "linux-mine"}
        for owner in ("", "linux73"):
            with TemporaryDirectory() as t, self.subTest(owner=owner):
                km = self._km(Path(t), installed, modules)
                km.get_running_kernel = lambda: "7.3.9-1-MANJARO"
                with patch.object(km, "running_kernel_owner", return_value=owner):
                    self.assertIsNone(km.running_kernel_in(["linux-mine"]))
                    self.assertEqual(
                        km.running_kernel_in(["linux73"]),
                        RunningKernel("linux73", certain=True),
                    )

    def test_series_planned_with_its_modules(self):
        """Installing linux-big73 from linux-big72 maps the modules across."""
        offered = [
            "linux-big73",
            "linux-big73-headers",
            "linux-big73-nvidia-open",
            "linux-big73-zfs",
        ]
        installed = {
            "linux-big72": "7.2.15-1",
            "linux-big72-headers": "7.2.15-1",
            "linux-big72-nvidia-open": "615.71.09-7021501",
            "linux-big72-zfs": "2.4.4-7021501",
        }
        with TemporaryDirectory() as t:
            modules = {"7.2.15-1-big": "linux-big72"}
            km = self._km(Path(t), installed, modules, offered)
            km.get_running_kernel = lambda: "7.2.15-1-big"
            with patch("core.pacman.install_error", return_value=None):
                plan = plan_kernel_install(km, "linux-big73")
        self.assertTrue(plan.allowed)
        self.assertEqual(plan.packages, offered)

    def test_kernel_before_series_stays_current(self):
        with TemporaryDirectory() as t:
            km = self._km(
                Path(t),
                {"linux-big": "7.2.7-2"},
                {"7.2.7-2-big": "linux-big"},
                ["mesa"],
            )
            kernels = {k["name"]: k for k in km.get_kernels()}
        # Without a kernel in them the repositories were not really read.
        self.assertEqual(kernels["linux-big"]["source"], "unknown")
        with TemporaryDirectory() as t:
            km = self._km(
                Path(t),
                {"linux-big": "7.2.7-2"},
                {"7.2.7-2-big": "linux-big"},
                ["linux-big", "linux-big73"],
            )
            kernels = {k["name"]: k for k in km.get_kernels()}
        self.assertEqual(kernels["linux-big"]["source"], "local")

    NVIDIA_SET = ("linux-big", "linux-big-headers", "linux-big-nvidia-open")

    def test_resolvable_set_is_offered(self):
        with (
            TemporaryDirectory() as t,
            patch("core.pacman.install_error", return_value=None) as resolve,
        ):
            km = self._nvidia_machine(Path(t), self.NVIDIA_SET)
            plan = plan_kernel_install(km, "linux-big")
        self.assertTrue(plan.allowed, plan.blocked_reason)
        self.assertEqual(plan.packages, list(self.NVIDIA_SET))
        resolve.assert_called_once_with(plan.packages)

    def test_unresolvable_set_is_blocked(self):
        """The repositories have linux-big 7.2.7-3, its module is for 7.2.7-2."""
        conflict = ":: unable to satisfy dependency 'linux-big=7.2.7-2'"
        with (
            TemporaryDirectory() as t,
            patch("core.pacman.install_error", return_value=conflict),
        ):
            km = self._nvidia_machine(Path(t), self.NVIDIA_SET)
            plan = plan_kernel_install(km, "linux-big")
        self.assertFalse(plan.allowed)
        self.assertIn("still being published", plan.blocked_reason)
        self.assertIn(conflict, plan.blocked_reason)

    def test_missing_nvidia_module_blocks_install(self):
        with TemporaryDirectory() as t:
            km = self._nvidia_machine(Path(t), self.NVIDIA_SET, driver="nvidia-580xx")
            plan = plan_kernel_install(km, "linux-big")
        self.assertFalse(plan.allowed)
        self.assertIn("linux-big-nvidia-580xx", plan.blocked_reason)

    def test_broadcom_and_bbswitch_follow_kernel(self):
        installed = {
            "linux71": "7.1.8-1",
            "linux71-broadcom-wl": "1",
            "linux71-bbswitch": "1",
        }
        offered = ["linux-big", "linux-big-headers", "linux-big-broadcom-wl"]
        with TemporaryDirectory() as t:
            modules = {"7.1.8-1-MANJARO": "linux71"}
            km = self._km(Path(t), installed, modules, offered)
            km.get_running_kernel = lambda: "7.1.8-1-MANJARO"
            plan = plan_kernel_install(km, "linux-big")
        self.assertFalse(plan.allowed)  # bbswitch has no linux-big build
        self.assertIn("linux-big-bbswitch", plan.blocked_reason)

    def test_headers_always_required(self):
        with TemporaryDirectory() as t:
            km = self._km(Path(t), {}, {}, ["linux-big"])
            km.get_running_kernel = lambda: "x"
            plan = plan_kernel_install(km, "linux-big")
        self.assertFalse(plan.allowed)
        self.assertIn("linux-big-headers", plan.blocked_reason)

    def test_other_kernel_names_missing_drivers(self):
        nvidia = {"linux71": "7.1.8-1", "linux71-nvidia-open": "1"}
        wifi = {"linux71": "7.1.8-1", "linux71-broadcom-wl": "1"}
        headers = "linux618-headers"
        extra = {"linux71-zfs": "1", "linux71-virtualbox-host-modules": "1"}
        damaged = ["error: database 'extra' is not valid"]
        # Installed, offered by the repositories, pacman's errors, named.
        cases = {
            "nvidia missing": (nvidia, [headers], (), "linux618-nvidia-open"),
            "wifi missing": (wifi, [headers], (), "linux618-broadcom-wl"),
            "no module package at all": (wifi, [], (), "linux618-broadcom-wl"),
            "in the plan": (nvidia, [headers, "linux618-nvidia-open"], (), ""),
            "no driver": ({"linux71": "7.1.8-1", **extra}, [headers], (), ""),
            "installed already": (
                {**wifi, "linux618-broadcom-wl": "1"},
                [headers],
                (),
                "",
            ),
            "dkms builds it": ({**nvidia, "nvidia-dkms": "1"}, [headers], (), ""),
            "dkms without headers": (
                {**nvidia, "nvidia-open-dkms": "1"},
                [],
                (),
                "linux618-nvidia-open",
            ),
            "dkms of another driver": (
                {**wifi, "nvidia-open-dkms": "1"},
                [headers],
                (),
                "linux618-broadcom-wl",
            ),
            "repositories unread": (nvidia, [headers], damaged, "'extra'"),
        }
        for name, (installed, offered, errors, named) in cases.items():
            with self.subTest(name), TemporaryDirectory() as t:
                modules = {"7.1.8-1-MANJARO": "linux71"}
                km = self._km(Path(t), installed, modules, offered, errors)
                km.get_running_kernel = lambda: "7.1.8-1-MANJARO"
                plan = plan_kernel_install(km, "linux618")
                self.assertTrue(plan.allowed)
                self.assertIn(named, plan.warning)
                self.assertEqual(bool(plan.warning), bool(named), plan.warning)
                if errors:
                    self.assertNotIn("linux618-nvidia-open", plan.warning)

    def test_removal_never_takes_another_kernel(self):
        """Removing linux72 must not take linux72-comm (maybe the running one)."""
        with TemporaryDirectory() as t:
            installed = {
                "linux72": "7.2.4-1",
                "linux72-headers": "7.2.4-1",
                "linux72-comm": "7.2.4-1",
                "linux72-comm-headers": "7.2.4-1",
                "linux-big": "7.2.7-2",
                "linux-big-headers": "7.2.7-2",
                "linux-big-nvidia-open": "7.2.7-2",
            }
            km = self._km(
                Path(t),
                installed,
                {
                    "7.2.4-1-MANJARO": "linux72",
                    "7.2.4-1-MANJARO-COMM": "linux72-comm",
                    "7.2.7-2-big": "linux-big",
                },
            )
            self.assertEqual(km.installed_modules("linux72"), ["linux72-headers"])
            self.assertEqual(
                sorted(km.installed_modules("linux-big")),
                ["linux-big-headers", "linux-big-nvidia-open"],
            )

    def test_plain_linux_removal_takes_its_modules(self):
        modules = [
            "linux-headers",
            "linux-nvidia",
            "linux-nvidia-580xx-open",
            "linux-broadcom-wl",
            "linux-bbswitch",
            "linux-acpi_call",
            "linux-virtualbox-host-modules",
            "linux-zfs",
            "linux-vhba-module",
        ]
        others = [
            "linux-firmware",
            "linux-firmware-nvidia",
            "linux-api-headers",
            "linux-atm",
            "linux-broadcast-bin",
            "linux-big",
            "linux-big-headers",
            "linux-big73",
            "linux-big73-nvidia-open",
            "linux-lts-headers",
            "linux-meta",
            "linux-nvidia-open-meta",
        ]
        installed = dict.fromkeys(["linux", *modules, *others], "7.3.9-1")
        with TemporaryDirectory() as t:
            km = self._km(Path(t), installed, {"7.3.9-1-arch": "linux"})
            self.assertEqual(km.installed_modules("linux"), modules)

    def test_removal_keeps_the_meta_packages(self):
        installed = dict.fromkeys(
            ["linux-lts", "linux-lts-headers", "linux-lts-meta", "linux-lts-zfs-meta"],
            "6.18.8-1",
        )
        with TemporaryDirectory() as t:
            km = self._km(Path(t), installed, {"6.18.8-1-lts": "linux-lts"})
            self.assertEqual(km.installed_modules("linux-lts"), ["linux-lts-headers"])

    def test_removal_keeps_the_lts_metapackages(self):
        installed = {
            "linux-big": "7.2.7-2",  # the kernel itself, before the series
            "linux-big-headers": "7.2.7-2",
            "linux-big-xone": "7.2.7-2",
            "linux-big-lts": "7.3-3",
            "linux-big-lts-headers": "7.3-3",
        }
        with TemporaryDirectory() as t:
            km = self._km(Path(t), installed, {"7.2.7-2-big": "linux-big"})
            self.assertEqual(
                km.installed_modules("linux-big"),
                ["linux-big-headers", "linux-big-xone"],
            )


class TestRepositoriesRead(unittest.TestCase):
    def _kernels(self):
        # Not the shared lists: each repository read a test describes is read.
        kernels = Kernels(pacman.PackageLists())
        kernels.lts_series = ["66", "612"]
        return kernels

    def _read_repositories(self, returncode, stdout="", stderr="", empty=()):
        """The kernels of a machine whose pacman answered this, the obsolete
        ones among them, and the manager."""
        mgr = self._kernels()

        def run(cmd, **_options):
            if cmd[0] == "pacman-conf":
                answer = (0, "core\nbig\n", "")
            elif "-Q" in cmd:
                answer = (0, "linux66 6.6.70-1\nlinux-big73 7.3.9-2\n", "")
            else:
                answer = (returncode, stdout, stderr)
            return subprocess.CompletedProcess(cmd, *answer)

        with TemporaryDirectory() as directory:
            for name in empty:
                (Path(directory) / f"{name}.db").touch()
            with (
                patch.object(mgr, "_modules_dir", Path(directory) / "modules"),
                patch.object(pacman, "_SYNC_DIR", Path(directory)),
                patch.object(pacman.subprocess, "run", side_effect=run),
            ):
                kernels = {k["name"]: k for k in mgr.get_kernels()}
        obsolete = [name for name, k in kernels.items() if k.get("obsolete")]
        return kernels, obsolete, mgr

    # pacman 7 in the C locale, recorded with copies of the databases.
    INCOMPLETE_READS = (
        (
            1,
            "",
            "warning: database file for 'core' does not exist (use '-Sy' to download)\n",
        ),
        (1, "", ""),
        (
            0,
            "big linux-big73 7.3.11-1\n",
            "warning: database file for 'core' does not exist (use '-Sy' to download)\n",
        ),
        (
            0,
            "big linux-big73 7.3.11-1\n",
            "error: could not open file /sync/core.db: Unrecognized archive format\n",
        ),
        (
            0,
            "big linux-big73 7.3.11-1\n",
            "error: could not parse package description file 'x/desc' from db 'core'\n",
        ),
    )

    def test_incomplete_read_makes_no_kernel_obsolete(self):
        for returncode, stdout, stderr in self.INCOMPLETE_READS:
            kernels, obsolete, mgr = self._read_repositories(returncode, stdout, stderr)
            with self.subTest(returncode=returncode, stderr=stderr):
                self.assertEqual(obsolete, [])
                self.assertTrue(mgr.repository_errors)
                self.assertEqual(sorted(kernels), ["linux-big73", "linux66"])
                self.assertEqual(kernels["linux66"]["source"], "unknown")

    def test_empty_database_makes_no_kernel_obsolete(self):
        # pacman reads a file of zero bytes as a repository without packages.
        answer = "big linux-big73 7.3.11-1\n"
        _kernels, obsolete, mgr = self._read_repositories(0, answer, empty=["core"])
        self.assertEqual(obsolete, [])
        self.assertTrue(mgr.repository_errors)
        # A disabled repository is not read at all.
        _kernels, obsolete, _mgr = self._read_repositories(0, answer, empty=["old"])
        self.assertEqual(obsolete, ["linux66"])

    def test_unrelated_warnings_keep_obsolete_kernels(self):
        for stderr in (
            "",
            "warning: linux66: local (6.6.70-1) is newer than core (6.6.60-1)\n",
            "warning: config file /etc/pacman.conf, line 9: directive 'X' not known\n",
        ):
            kernels, obsolete, mgr = self._read_repositories(
                0, "big linux-big73 7.3.11-1\n", stderr
            )
            with self.subTest(stderr=stderr):
                self.assertEqual(obsolete, ["linux66"])
                self.assertEqual(list(kernels), ["linux-big73", "linux66"])
                self.assertEqual(mgr.repository_errors, [])

    def test_only_kernels_are_listed(self):
        mgr = self._kernels()
        mgr.packages = package_lists(
            offered=["linux612", "python", "linux612-headers", "linux612-nvidia"]
        )
        with patch.object(mgr, "_modules_dir", Path("/nonexistent")):
            kernels = mgr.get_kernels()
        self.assertEqual(
            kernels,
            [
                {
                    "name": "linux612",
                    "version": "2-1",
                    "repository": "extra",
                    "installed": False,
                    "lts": True,
                }
            ],
        )


class TestNames(unittest.TestCase):
    def test_kernels_apart_from_their_modules(self):
        for name in (
            "linux",
            "linux66",
            "linux612",
            "linux-lts",
            "linux612-lts",
            "linux612-rt",
            "linux-xanmod",
            "linux612-xanmod",
            "linux-xanmod-lts-x64v3",
            "linux-cachyos",
            "linux-cachyos-lts",
            "linux-big72",
        ):
            with self.subTest(name=name):
                self.assertTrue(kernel_names.is_kernel(name))
        for name in (
            "linux612-headers",
            "linux612-nvidia",
            "linux612-virtualbox-host-modules",
            "linux-cachyos-headers",
            "linux-big",  # the metapackage that follows the current series
            "linux-big-headers",
            "linux-big73-nvidia-open",
            "linux-firmware",
            "linux72-comm",
            "mesa",
        ):
            with self.subTest(name=name):
                self.assertFalse(kernel_names.is_kernel(name))

    def test_what_a_name_tells(self):
        kernels = Kernels(package_lists())
        kernels.lts_series = ["66", "612"]
        for name, flags in (
            ("linux612-rt", {"rt"}),
            ("linux-lts", {"lts"}),
            ("linux66", {"lts"}),
            ("linux613", set()),
            ("linux-xanmod", {"xanmod"}),
            ("linux-xanmod-lts-x64v3", {"xanmod", "lts", "opt_level"}),
            ("linux-cachyos-lts", {"cachyos", "lts"}),
            ("linux-big73", {"big"}),
        ):
            with self.subTest(name=name):
                kernel = kernels._kernel(name, "1-1", installed=False)
                self.assertEqual(
                    kernel.keys() - {"name", "version", "installed"}, flags
                )
