"""
Tests for driver detection and installation fixes: USB driver bindings,
wired link diagnostics, category normalization, repo/AUR routing,
cancellation and the asset database consistency.
"""

import io
import os
import sys
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock, patch

sys.path.insert(
    0,
    os.path.join(os.path.dirname(__file__), "..", "usr", "share", "big-driver-manager"),
)

# The driver data moved to big-driver-manager-cli (installed, the sibling
# clone, or $BDM_CLI_DIR); conftest put core_path on the path.
import core_path

_ASSETS = core_path.core_dir() / "assets"
_APP_DIR = Path(__file__).resolve().parent.parent / "usr/share/big-driver-manager"
assert (_ASSETS / "device-ids").is_dir(), _ASSETS


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _make_usb_device(
    base: Path, name: str, vid: str, pid: str, driver: str | None
) -> None:
    """Create a fake /sys/bus/usb/devices entry with one interface."""
    dev = base / name
    _write(dev / "idVendor", f"{vid}\n")
    _write(dev / "idProduct", f"{pid}\n")
    intf = base / f"{name}:1.0"
    intf.mkdir(parents=True)
    # Real sysfs has interfaces both as siblings and inside the device dir
    (dev / f"{name}:1.0").symlink_to(intf)
    if driver:
        drv_dir = base.parent / "drivers" / driver
        drv_dir.mkdir(parents=True, exist_ok=True)
        (intf / "driver").symlink_to(drv_dir)


class TestPeripheralBrand(unittest.TestCase):
    """A brand is suggested for its printers, not for anything it makes."""

    def _detected(
        self,
        interface_class: str,
        subclass: str,
        driver: str | None,
        label: str = "",
    ) -> tuple[bool, bool]:
        from core import hardware_detect
        from core.driver_database import PeripheralEntry

        printer = PeripheralEntry("p", "p", "", usb_vendor_ids=["413C"])
        scanner = PeripheralEntry("s", "s", "", usb_vendor_ids=["413C"])
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "devices"
            _make_usb_device(base, "1-2", "413c", "2107", driver)
            _write(base / "1-2:1.0" / "bInterfaceClass", f"{interface_class}\n")
            _write(base / "1-2:1.0" / "bInterfaceSubClass", f"{subclass}\n")
            _write(base / "1-2:1.0" / "interface", f"{label}\n")
            with (
                patch.object(hardware_detect, "_USB_SYSFS", base),
                patch.object(hardware_detect, "detect_usb_devices", return_value=[]),
            ):
                hardware_detect.update_peripheral_install_status(
                    SimpleNamespace(printers=[printer], scanners=[scanner]),
                    installed_cache=set(),
                )
        return printer.detected, scanner.detected

    def test_only_a_printer_or_scanner_counts(self):
        for device, interface, expected in (
            ("keyboard", ("03", "01", "usbhid"), (False, False)),
            ("all-in-one", ("07", "01", "usblp"), (True, True)),
            ("flatbed scanner", ("ff", "ff", None), (False, True)),
            ("scanner in use", ("ff", "ff", "usbfs"), (False, True)),
            ("modem", ("ff", "ff", "option"), (False, False)),
            ("phone being debugged", ("ff", "42", None), (False, False)),
            ("phone sharing files", ("ff", "ff", None, "MTP"), (False, False)),
        ):
            with self.subTest(device=device):
                self.assertEqual(self._detected(*interface), expected)

    def test_only_the_driver_for_the_model_names_the_device(self):
        from core import hardware_detect
        from core.driver_database import PeripheralEntry

        brand = PeripheralEntry("a", "a", "", usb_vendor_ids=["04F9"])
        model = PeripheralEntry("b", "b", "", usb_ids=[("04F9", "02D0")])
        device = hardware_detect.DetectedDevice("usb", "04F9", "02D0", "DCP-1510")
        with (
            patch.object(hardware_detect, "_usb_vendors_with", return_value={"04F9"}),
            patch.object(hardware_detect, "detect_usb_devices", return_value=[device]),
        ):
            hardware_detect.update_peripheral_install_status(
                SimpleNamespace(printers=[brand, model], scanners=[]),
                installed_cache=set(),
            )
        self.assertEqual((brand.detected, brand.detected_device_name), (True, None))
        self.assertEqual(
            (model.detected, model.detected_device_name), (True, "DCP-1510")
        )


class TestUsbDriverBindings(unittest.TestCase):
    """USB devices must report the kernel driver bound to their interfaces."""

    def test_bound_driver_is_reported(self):
        from core.hardware_detect import _usb_drivers_by_id

        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "devices"
            _make_usb_device(base, "2-2.3", "0bda", "8153", "r8152")
            _make_usb_device(base, "3-1", "0bda", "8179", None)
            drivers = _usb_drivers_by_id(base)

        self.assertEqual(drivers, {("0BDA", "8153"): "r8152"})

    def test_a_generic_claim_is_not_a_driver(self):
        from core.hardware_detect import _usb_drivers_by_id

        for driver in ("usbfs", "usbhid"):
            with self.subTest(driver=driver), TemporaryDirectory() as tmp:
                base = Path(tmp) / "devices"
                _make_usb_device(base, "1-4", "1234", "5678", driver)
                self.assertEqual(_usb_drivers_by_id(base), {})

    def test_missing_sysfs_returns_empty(self):
        from core.hardware_detect import _usb_drivers_by_id

        self.assertEqual(_usb_drivers_by_id(Path("/nonexistent/usb")), {})

    @patch("core.hardware_detect._usb_drivers_by_id")
    @patch("core.hardware_detect._run")
    def test_detect_usb_devices_sets_driver(self, mock_run, mock_drivers):
        from core.hardware_detect import detect_usb_devices

        mock_run.return_value = (
            "Bus 002 Device 005: ID 0bda:8153 Realtek Semiconductor Corp. "
            "RTL8153 Gigabit Ethernet Adapter\n"
        )
        mock_drivers.return_value = {("0BDA", "8153"): "r8152"}
        devices = detect_usb_devices()
        self.assertEqual(devices[0].driver_in_use, "r8152")

    def test_working_usb_adapter_is_not_flagged_as_needed(self):
        """The RTL8153 case: in-kernel r8152 driver means no alert."""
        from core.driver_database import DriverModule
        from core.hardware_detect import DetectedDevice, match_modules

        module = DriverModule(
            name="r8152",
            category="ethernet",
            description="",
            package="r8152-dkms",
            usb_ids=[("0BDA", "8153")],
        )
        db = MagicMock()
        db.modules = [module]
        device = DetectedDevice(
            bus="usb",
            vendor_id="0BDA",
            device_id="8153",
            name="RTL8153",
            driver_in_use="r8152",
        )
        match_modules(db, [device], installed_cache=set())
        self.assertTrue(module.device_has_driver)
        self.assertEqual(module.device_driver, "r8152")


class TestWiredLinks(unittest.TestCase):
    """Wired link diagnostics read from /sys/class/net."""

    def _iface(self, base: Path, name: str, driver: str = "r8152", **files):
        iface = base / name
        iface.mkdir(parents=True)
        dev = base.parent / "dev" / name
        drv = base.parent / "drivers" / driver
        dev.mkdir(parents=True)
        drv.mkdir(parents=True, exist_ok=True)
        (dev / "driver").symlink_to(drv)
        (iface / "device").symlink_to(dev)
        _write(iface / "type", files.pop("type", "1") + "\n")
        for fname, value in files.items():
            _write(iface / fname, value + "\n")
        return iface

    def test_link_states(self):
        from core.hardware_detect import detect_wired_links

        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "net"
            self._iface(base, "enp0s13f0u2u3", carrier="0", speed="-1")
            self._iface(base, "enp3s0", driver="r8169", carrier="1", speed="1000")
            self._iface(base, "enp4s0", driver="e1000e")  # down: no carrier
            wifi = self._iface(base, "wlp2s0", driver="rtw89_8852be", carrier="1")
            (wifi / "wireless").mkdir()
            (base / "docker0").mkdir()  # virtual: no device link
            links = {link.interface: link for link in detect_wired_links(base)}

        self.assertEqual(set(links), {"enp0s13f0u2u3", "enp3s0", "enp4s0"})
        self.assertIs(links["enp0s13f0u2u3"].carrier, False)
        self.assertEqual(links["enp0s13f0u2u3"].driver, "r8152")
        self.assertIsNone(links["enp0s13f0u2u3"].speed_mbps)
        self.assertIs(links["enp3s0"].carrier, True)
        self.assertEqual(links["enp3s0"].speed_mbps, 1000)
        self.assertIsNone(links["enp4s0"].carrier)


class TestCategoryNormalization(unittest.TestCase):
    def test_normalize(self):
        from core.driver_database import normalize_category

        self.assertEqual(normalize_category("Bluetooth"), "bluetooth")
        self.assertEqual(normalize_category(" WIFI\n"), "wifi")
        self.assertEqual(normalize_category("wireless"), "wifi")
        self.assertEqual(normalize_category("Network"), "other")
        self.assertEqual(normalize_category("banana"), "other")

    def test_loader_normalizes(self):
        from core.driver_database import DriverDatabase

        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            _write(base / "device-ids" / "x" / "category", "Bluetooth")
            _write(base / "device-ids" / "x" / "pkg", "x-dkms\n")
            db = DriverDatabase(assets_dir=base)
        self.assertEqual(db.modules[0].category, "bluetooth")


class TestAssetDatabase(unittest.TestCase):
    """The shipped asset files must only use categories the UI shows."""

    # Firmware categories that have a page (see Window._populate_category_sections)
    _FIRMWARE_PAGES: ClassVar = {
        "wifi",
        "bluetooth",
        "dvb",
        "sound",
        "webcam",
        "touchscreen",
        "printer3d",
        "scanner",
        "other",
    }

    def test_device_id_categories_are_valid(self):
        from core.driver_database import MODULE_CATEGORIES

        for cat_file in sorted((_ASSETS / "device-ids").glob("*/category")):
            raw = cat_file.read_text().strip()
            with self.subTest(module=cat_file.parent.name):
                self.assertIn(raw, MODULE_CATEGORIES)

    def test_firmware_categories_have_pages(self):
        for cat_file in sorted((_ASSETS / "firmware").glob("*/category")):
            with self.subTest(firmware=cat_file.parent.name):
                cats = cat_file.read_text().split()
                self.assertTrue(cats)
                self.assertTrue(set(cats) <= self._FIRMWARE_PAGES, cats)

    def test_text_files_end_with_newline(self):
        for pattern in ("device-ids/*/pkg", "device-ids/*/category"):
            for path in sorted(_ASSETS.glob(pattern)):
                with self.subTest(path=str(path.relative_to(_ASSETS))):
                    data = path.read_bytes()
                    self.assertTrue(data.strip(), "empty file")
                    self.assertTrue(data.endswith(b"\n"))


class TestRepoAvailability(unittest.TestCase):
    def test_mark_repo_availability(self):
        from core.driver_database import DriverModule
        from core.hardware_detect import mark_repo_availability

        in_repo = DriverModule("a", "wifi", "", "broadcom-wl-dkms")
        aur = DriverModule("b", "wifi", "", "rtw89-dkms-git")
        db = MagicMock()
        db.all_entries.return_value = [in_repo, aur]

        mark_repo_availability(db, {"broadcom-wl-dkms"})
        self.assertTrue(in_repo.in_repo)
        self.assertFalse(aur.in_repo)

        mark_repo_availability(db, set())  # pacman query failed
        self.assertIsNone(aur.in_repo)

    def test_missing_dkms_prerequisites(self):
        from core.driver_installer import missing_dkms_prerequisites

        installed = {"linux618", "linux618-headers", "linux72-comm", "linux-firmware"}
        available = {
            "dkms",
            "base-devel",
            "linux618-headers",
            "linux72-comm-headers",
        }
        self.assertEqual(
            missing_dkms_prerequisites(installed, available),
            ["dkms", "base-devel", "linux72-comm-headers"],
        )
        self.assertEqual(
            missing_dkms_prerequisites(installed | available, available), []
        )


class TestDriverInstallerRouting(unittest.TestCase):
    """Every driver goes through Pamac: repository packages directly, AUR
    ones built in the same transaction as their DKMS prerequisites."""

    def _install(self, package):
        from core.driver_installer import DriverInstaller

        inst = DriverInstaller()
        with patch.object(inst, "run_pamac_installer") as pamac:
            inst.install_package(package)
        pamac.assert_called_once()
        return pamac.call_args.args[0], pamac.call_args.kwargs["build"]

    @patch("core.driver_installer.fetch_repo_package_set")
    def test_repo_package_is_installed(self, mock_repo):
        mock_repo.return_value = {"broadcom-wl-dkms"}
        self.assertEqual(self._install("broadcom-wl-dkms"), (["broadcom-wl-dkms"], []))

    @patch("core.driver_installer.fetch_installed_set")
    @patch("core.driver_installer.fetch_repo_package_set")
    def test_aur_dkms_builds_with_prerequisites(self, mock_repo, mock_inst):
        mock_repo.return_value = {"dkms", "base-devel", "linux72-comm-headers"}
        mock_inst.return_value = {"linux72-comm", "base-devel"}
        install, build = self._install("rtw89-dkms-git")
        self.assertEqual(install, ["dkms", "linux72-comm-headers"])
        self.assertEqual(build, ["rtw89-dkms-git"])

    @patch("core.driver_installer.fetch_repo_package_set")
    def test_aur_non_dkms_is_only_built(self, mock_repo):
        mock_repo.return_value = {"mesa"}
        self.assertEqual(
            self._install("some-printer-driver"), ([], ["some-printer-driver"])
        )

    @patch("core.driver_installer.fetch_repo_package_set")
    def test_unreadable_repositories_build_nothing(self, mock_repo):
        # pacman -Slq failed: Pamac resolves the name, never an AUR build.
        mock_repo.return_value = set()
        self.assertEqual(self._install("broadcom-wl"), (["broadcom-wl"], []))

    def test_removal_goes_through_pamac(self):
        from core.driver_installer import DriverInstaller

        inst = DriverInstaller()
        with patch.object(inst, "run_pamac_installer") as pamac:
            inst.remove_package("r8168")
        self.assertEqual(pamac.call_args.kwargs["remove"], ["r8168"])


class TestErrorHints(unittest.TestCase):
    def test_target_not_found_sets_hint(self):
        from core.base_manager import BaseManager

        mgr = BaseManager()
        mgr._last_output_lines = ["error: target not found: rtw89-dkms-git"]
        out = MagicMock()
        mgr._suggest_error_recovery(out)
        self.assertIsNotNone(mgr.last_error_hint)
        self.assertIn("AUR", mgr.last_error_hint)
        self.assertNotIn("-Sy'", mgr.last_error_hint)  # no partial upgrades


class TestSyncAge(unittest.TestCase):
    def test_uses_last_sync_from_log(self):
        import core.package_manager as pm

        with TemporaryDirectory() as tmp:
            sync = Path(tmp) / "sync"
            sync.mkdir()
            old = time.time() - 40 * 86400
            os.utime(sync, (old, old))
            log = Path(tmp) / "pacman.log"
            recent = time.strftime(
                "%Y-%m-%dT%H:%M:%S-0300", time.localtime(time.time() - 2 * 86400)
            )
            log.write_text(
                "[2020-01-01T10:00:00-0300] [PACMAN] synchronizing package lists\n"
                f"[{recent}] [PACMAN] synchronizing package lists\n"
            )
            with (
                patch.object(pm, "_PACMAN_SYNC_DIR", sync),
                patch.object(pm, "_PACMAN_LOG", log),
            ):
                age = pm.last_sync_age_days()
        self.assertAlmostEqual(age, 2, delta=0.1)

    def test_unknown_when_nothing_readable(self):
        import core.package_manager as pm

        with (
            patch.object(pm, "_PACMAN_SYNC_DIR", Path("/nonexistent/sync")),
            patch.object(pm, "_PACMAN_LOG", Path("/nonexistent/pacman.log")),
        ):
            self.assertIsNone(pm.last_sync_age_days())


class TestRecommendationsAvailability(unittest.TestCase):
    def test_unavailable_packages_are_not_recommended(self):
        from ui.mesa_data import _get_recommendations

        pkg_manager = MagicMock()
        all_missing, _ = _get_recommendations(
            {"amd"},
            pkg_manager,
            "stable",
            False,
            intel_gens=frozenset(),
            installed_set=set(),
        )
        self.assertTrue(all_missing)
        keep = all_missing[0]["name"]
        filtered, _ = _get_recommendations(
            {"amd"},
            pkg_manager,
            "stable",
            False,
            intel_gens=frozenset(),
            installed_set=set(),
            available_set={keep},
        )
        self.assertEqual([p["name"] for p in filtered], [keep])


class TestVideoPackageRules(unittest.TestCase):
    """Home recommends exactly the packages the Video page lists for the GPU.

    Oracles: intel-media-driver is "VAAPI for Broadwell+ iGPUs" and
    libva-intel-driver covers the older Intel GPUs (pacman -Si descriptions);
    libva-nvidia-driver, cuda and opencl-nvidia need the proprietary driver.
    """

    def _both(self, vendors, proprietary, intel_gens):
        from ui.mesa_data import (
            _PURPOSE_SECTIONS,
            _get_recommendations,
            _init_purpose_sections,
            _section_packages,
        )

        _init_purpose_sections()
        missing, _ = _get_recommendations(
            vendors,
            MagicMock(),
            "stable",
            proprietary,
            intel_gens=intel_gens,
            installed_set=set(),
        )
        listed = {
            pkg["name"]
            for section in _PURPOSE_SECTIONS
            for pkg in _section_packages(
                section, vendors, proprietary, intel_gens, show_all=False
            )
            if pkg.get("recommend", True)
        }
        return {pkg["name"] for pkg in missing}, listed

    def test_intel_gen12_gets_media_driver_only(self):
        home, page = self._both({"intel"}, False, frozenset({12}))
        self.assertIn("intel-media-driver", home)
        self.assertNotIn("libva-intel-driver", home)
        self.assertEqual(home, page)

    def test_each_intel_gpu_gets_its_media_driver(self):
        # Haswell graphics beside an Arc card: each needs its own VAAPI driver.
        home, page = self._both({"intel"}, False, frozenset({7, 12}))
        self.assertLessEqual({"intel-media-driver", "libva-intel-driver"}, home)
        self.assertEqual(home, page)

    def test_cuda_toolkit_is_listed_not_recommended(self):
        # libcuda ships with nvidia-utils; the cuda package is the developer
        # toolkit (pacman -Si cuda), so the Video page offers it under
        # Development and the home card never asks to install it.
        home, page = self._both({"nvidia"}, True, frozenset())
        self.assertNotIn("cuda", home)
        self.assertNotIn("cuda", page)
        self.assertIn("opencl-nvidia", home)

        from ui.mesa_data import _PURPOSE_SECTIONS, _section_packages

        development = next(s for s in _PURPOSE_SECTIONS if s["id"] == "development")
        listed = _section_packages(
            development, {"nvidia"}, True, frozenset(), show_all=False
        )
        self.assertEqual([pkg["name"] for pkg in listed], ["cuda"])

    def test_nouveau_gets_no_proprietary_packages(self):
        home, page = self._both({"nvidia"}, False, frozenset())
        for name in ("cuda", "opencl-nvidia", "libva-nvidia-driver"):
            self.assertNotIn(name, page)
        # libva-mesa-driver comes with Mesa Stable: listed, not recommended
        self.assertEqual(home, page - {"libva-mesa-driver"})


class TestIntelGeneration(unittest.TestCase):
    """Names are pci.ids device names (lspci); generations are Intel's: Sandy
    Bridge 6, Ivy Bridge and Haswell 7, Skylake to Coffee Lake 9, Xe 12."""

    def test_generation_from_lspci_name(self):
        from ui.mesa_data import _intel_gen_from_name

        table = [
            ("2nd Generation Core Processor Family Integrated Graphics Controller", 6),
            (
                "Xeon E3-1200/2nd Generation Core Processor Family Integrated Graphics Controller",
                6,
            ),
            ("Xeon E3-1200 v2/3rd Gen Core processor Graphics Controller", 7),
            (
                "Xeon E3-1200 v3/4th Gen Core Processor Integrated Graphics Controller",
                7,
            ),
            ("HD Graphics 620", 9),
            ("Crystal Well Integrated Iris Pro Graphics 5200", 7),
            ("Broadwell-DT/H GT3 [Iris Pro Graphics 6200]", 8),
            ("Broadwell-DT GT3 [Iris Pro Graphics P6300]", 8),
            ("Skylake-H GT4 [Iris Pro Graphics P580]", 9),
            ("Alder Lake-P GT2 [Iris Xe Graphics]", 12),
            ("Unknown Graphics Controller", 0),
        ]
        for name, gen in table:
            with self.subTest(name=name):
                self.assertEqual(_intel_gen_from_name(f"Intel Corporation {name}"), gen)

    def test_unknown_intel_gpu_drops_generation_rules(self):
        from ui.mesa_data import _intel_generations

        known = {"gpus": [{"intel_gen": 7}, {"intel_gen": 12}, {"name": "AMD"}]}
        self.assertEqual(_intel_generations(known), {7, 12})
        unknown = {"gpus": [{"intel_gen": 0}, {"intel_gen": 12}]}
        self.assertEqual(_intel_generations(unknown), frozenset())

    def test_generation_limits_vulkan_and_compute(self):
        # Oracles: Mesa's Vulkan drivers start at Gen 7 (hasvk: Ivy Bridge to
        # Broadwell; anv: Skylake on); compute-runtime supports Gen 12 on and
        # moved Gen 8 to 11 to legacy packages (intel/compute-runtime README).
        from ui.mesa_data import _get_recommendations

        def recommended(gen):
            missing, _ = _get_recommendations(
                {"intel"},
                MagicMock(),
                "stable",
                False,
                intel_gens=frozenset({gen}),
                installed_set=set(),
            )
            return {pkg["name"] for pkg in missing}

        self.assertFalse({"vulkan-intel", "intel-compute-runtime"} & recommended(6))
        self.assertIn("vulkan-intel", recommended(9))
        self.assertNotIn("intel-compute-runtime", recommended(9))
        self.assertIn("intel-compute-runtime", recommended(12))


class TestKernelCoveredDrivers(unittest.TestCase):
    """Third-party drivers are not suggested for devices that already work."""

    def test_suggestion_rules(self):
        from core.driver_database import DriverModule
        from ui.category_page import _covered_by_kernel, _is_suggested

        working = DriverModule("r8152", "ethernet", "", "r8152-dkms")
        working.detected, working.device_has_driver = True, True
        missing = DriverModule("rtl8821cu", "wifi", "", "rtl8821cu-dkms-git")
        missing.detected = True
        absent = DriverModule("mt76", "wifi", "", "mt76-dkms-git")

        self.assertTrue(_covered_by_kernel(working))
        self.assertFalse(_is_suggested(working))
        self.assertTrue(_is_suggested(missing))
        self.assertFalse(_is_suggested(absent))

    def test_confirm_dialog_warns_about_builtin_driver(self):
        from ui.base_page import install_confirm_body
        from utils.i18n import _

        body = install_confirm_body("r8152-dkms", False, "r8152")
        self.assertIn("r8152", body.split("\n\n", 1)[1])
        # Compare with the translated string: the suite runs in any locale
        self.assertEqual(install_confirm_body("x", True), _("Install {}?").format("x"))

    def test_compiled_driver_under_secure_boot_is_announced(self):
        from ui import base_page

        for on, package, warned in (
            (True, "r8125-dkms", True),
            (False, "r8125-dkms", False),
            (True, "b43-firmware", False),
        ):
            with (
                self.subTest(on=on, package=package),
                patch.object(base_page, "secure_boot_enabled", return_value=on),
            ):
                body = base_page.install_confirm_body(package, True)
                self.assertEqual("Secure Boot" in body, warned)

    def test_nvidia_module_built_here_only_without_a_package(self):
        from core.gpu_drivers import compiles_module

        repo = {"linux-big-nvidia-580xx", "linux612-nvidia-580xx-open"}
        for kernels, compiled in (
            (["linux-big"], False),
            (["linux-big", "linux612"], True),
        ):
            with self.subTest(kernels=kernels):
                self.assertEqual(
                    compiles_module("nvidia-580xx", kernels, repo), compiled
                )


class TestNotificationIgnoreList(unittest.TestCase):
    """ "Don't alert again" must also silence hotplug notifications."""

    def _load_dialog(self):
        import importlib.util

        path = _APP_DIR / "udev-driver-dialog.py"
        spec = importlib.util.spec_from_file_location("udev_driver_dialog", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_ignored_device_is_detected_case_insensitively(self):
        dlg = self._load_dialog()
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}),
        ):
            key = dlg._blacklist_key("device-ids", "0bda", "8153", "r8152-dkms")
            self.assertFalse(dlg._is_blacklisted(key))
            dlg._save_blacklist(["0BDA:8153"])
            self.assertTrue(dlg._is_blacklisted(key))
            other = dlg._blacklist_key("device-ids", "0BDA", "8179", "x")
            self.assertFalse(dlg._is_blacklisted(other))

    def test_damaged_list_is_refused(self):
        """Guards: persisted data: a damaged list is reported, never read as
        an empty one that the next ignore would write over silently."""
        dlg = self._load_dialog()
        with (
            TemporaryDirectory() as tmp,
            patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}),
        ):
            path = Path(dlg._blacklist_path())
            path.parent.mkdir(parents=True)
            for damaged in ('["0BDA:81', '{"0BDA:8153": true}'):
                path.write_text(damaged, encoding="utf-8")
                with self.assertRaises(ValueError):
                    dlg._load_blacklist()
                with patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    self.assertFalse(dlg._is_blacklisted("0BDA:8153"))
                self.assertIn("not read", stderr.getvalue())

    def test_failed_write_keeps_the_list(self):
        """Guards: persisted data: a write that fails leaves the previous list
        whole and no temporary file behind."""
        from utils.state_file import replace_file

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ignored_devices.json"
            replace_file(str(path), '["0BDA:8153"]')
            with self.assertRaises(UnicodeEncodeError):
                replace_file(str(path), '["\ud800"]')
            self.assertEqual(path.read_text(encoding="utf-8"), '["0BDA:8153"]')
            self.assertEqual(os.listdir(tmp), ["ignored_devices.json"])

    def test_firmware_key_uses_package(self):
        dlg = self._load_dialog()
        self.assertEqual(
            dlg._blacklist_key("firmware", "0000", "0000", "b43-firmware"),
            "fw:b43-firmware",
        )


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
        from core.kernel_manager import KernelManager

        pm = MagicMock()
        pm.get_installed_packages.return_value = [
            {"name": n, "version": v} for n, v in installed.items()
        ]
        km = KernelManager(package_manager=pm)
        km._modules_dir = base
        km._lts_versions = ["618", "612"]
        km._search_kernel_packages = lambda _pattern: [
            {"name": n, "version": "1.0-1", "repository": "core"} for n in repo
        ]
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
        from core.kernel_manager import scan_module_kernels

        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._real_system(tmp)
            kvers = [e["kver"] for e in scan_module_kernels(tmp)]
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

    def test_local_kernels_listed_and_not_obsolete(self):
        from core.kernel_manager import KernelManager

        with TemporaryDirectory() as t:
            km = self._real_system(Path(t))
            available = km.get_available_kernels()
            installed = km.get_installed_kernels()
            obsolete = KernelManager.compute_obsolete_kernels(
                installed, available, km.get_running_kernel_package()
            )
        page = {k["name"]: k for k in available if k.get("installed")}
        self.assertEqual(page["linux71-comm"]["source"], "local")
        self.assertEqual(page["linux72-comm"]["source"], "local")
        self.assertNotIn("source", page["linux618"])
        self.assertEqual(obsolete, [])

    def test_installed_kernel_keeps_its_version(self):
        with TemporaryDirectory() as t:
            available = self._real_system(Path(t)).get_available_kernels()
        page = {k["name"]: k for k in available}
        self.assertEqual(page["linux618"]["installed_version"], "6.18.50-1")
        self.assertEqual(page["linux618"]["version"], "1.0-1")
        self.assertNotIn("installed_version", page["linux612"])

    def test_eol_official_kernel_is_still_obsolete(self):
        from core.kernel_manager import KernelManager

        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._modules(tmp, "6.1.100-1-MANJARO", "linux61")
            self._modules(tmp, "6.18.50-1-MANJARO", "linux618")
            km = self._manager(
                tmp, {"linux61": "6.1.100-1", "linux618": "6.18.50-1"}, ["linux618"]
            )
            km.get_running_kernel = lambda: "6.18.50-1-MANJARO"
            available = km.get_available_kernels()
            obsolete = KernelManager.compute_obsolete_kernels(
                km.get_installed_kernels(), available, "linux618"
            )
        self.assertEqual([k["name"] for k in obsolete], ["linux61"])
        self.assertNotIn("linux61", {k["name"] for k in available})

    def test_manual_kernel_detected(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._modules(tmp, "6.20.0-custom", None)
            self._modules(tmp, "6.18.50-1-MANJARO", "linux618")
            km = self._manager(tmp, {"linux618": "6.18.50-1"}, ["linux618"])
            km.get_running_kernel = lambda: "6.20.0-custom"
            manual = [
                k for k in km.get_available_kernels() if k.get("source") == "manual"
            ]
            running = km.get_running_kernel_package()
        self.assertEqual([k["name"] for k in manual], ["6.20.0-custom"])
        self.assertEqual(running, "6.20.0-custom")

    def test_stale_pkgbase_of_removed_package_is_ignored(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            self._modules(tmp, "7.0.1-1-MANJARO-COMM", "linux70-comm")
            km = self._manager(tmp, {}, [])
            self.assertEqual(km.get_installed_kernels(), [])

    def test_origin_badges(self):
        from ui.kernel_card_builder import classify_kernel

        local = classify_kernel({"name": "linux72-comm", "source": "local"})
        manual = classify_kernel({"name": "6.20.0-custom", "source": "manual"})
        self.assertIn("accent", [style for _t, style in local.badge_entries])
        self.assertIn("warning", [style for _t, style in manual.badge_entries])

    def test_testing_flag_follows_shown_version(self):
        from ui.kernel_card_builder import classify_kernel

        for kernel, testing in (
            ({"name": "linux-big", "version": "7.4.0rc2-1"}, True),
            # Installed stable, the repositories offer the release candidate.
            (
                {
                    "name": "linux-big",
                    "version": "7.4.0rc2-1",
                    "installed_version": "7.3.1-1",
                },
                False,
            ),
            (
                {
                    "name": "linux-big",
                    "version": "7.3.1-1",
                    "installed_version": "7.4.0rc1-1",
                },
                True,
            ),
        ):
            with self.subTest(kernel=kernel):
                self.assertEqual(classify_kernel(kernel).is_testing, testing)


class TestRunningKernelNeverRemoved(unittest.TestCase):
    """As mhwd-kernel: the running kernel is never removed, however it is named.

    pacman itself would remove it without a word. The check asks pacman which
    package owns /usr/lib/modules/$(uname -r)/vmlinuz, and also uses the
    name the kernel list gives the running kernel: either one is enough.
    """

    def _km(self, owner: str, running_name: str):
        from core.kernel_manager import KernelManager

        km = KernelManager(package_manager=MagicMock())
        km._thread_launcher = lambda target, args: target(*args)
        km.get_running_kernel = lambda: "7.2.15-2-big"
        km.get_running_kernel_package = lambda: running_name
        km.running_kernel_owner = lambda: owner
        return km

    def test_owner_is_asked_for_the_running_image(self):
        from core.kernel_manager import KernelManager

        km = KernelManager(package_manager=MagicMock())
        km.get_running_kernel = lambda: "7.2.15-2-big"
        result = MagicMock(returncode=0, stdout="linux-big72\n")
        with patch("core.kernel_manager.subprocess.run", return_value=result) as run:
            self.assertEqual(km.running_kernel_owner(), "linux-big72")
        command = run.call_args.args[0]
        self.assertEqual(command[:2], ["pacman", "-Qqo"])
        self.assertTrue(command[2].endswith("/7.2.15-2-big/vmlinuz"), command)

        with patch(
            "core.kernel_manager.subprocess.run",
            return_value=MagicMock(returncode=1, stdout=""),
        ):
            self.assertEqual(km.running_kernel_owner(), "")
        with patch("core.kernel_manager.subprocess.run", side_effect=OSError):
            self.assertEqual(km.running_kernel_owner(), "")

    def test_either_answer_is_enough(self):
        from core.kernel_manager import RunningKernel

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

    def test_remove_kernel_refuses_before_running_pamac(self):
        for owner, guess, words in (
            ("linux-big72", "", "linux-big72 is the running kernel"),
            ("", "linux-big72", "linux-big72 may be the running kernel"),
        ):
            km = self._km(owner, guess)
            km._pamac_transaction = MagicMock()
            output, done = [], []
            km.remove_kernels(
                [{"name": "linux-big72"}],
                packages=["linux-big72", "linux-big72-headers"],
                output_callback=output.append,
                complete_callback=done.append,
            )
            with self.subTest(words=words):
                km._pamac_transaction.assert_not_called()
                self.assertEqual(done, [False])
                self.assertIn(words, "".join(output))

    def test_remove_kernel_goes_on_for_another_kernel(self):
        km = self._km("linux-big73", "linux-big73")
        km._pamac_transaction = MagicMock()
        km.remove_kernels([{"name": "linux-big72"}], packages=["linux-big72"])
        km._pamac_transaction.assert_called_once()
        self.assertEqual(km._pamac_transaction.call_args.args[1], ["linux-big72"])

    def test_the_command_line_refuses_it_too(self):
        import argparse
        import io
        from contextlib import redirect_stderr, redirect_stdout

        from core import kernel_cli

        km = self._km("linux-big72", "")
        km.get_installed_kernels = lambda: [
            {"name": "linux-big72", "version": "7.2.15-2", "installed": True},
            {"name": "linux-big73", "version": "7.3.1-1", "installed": True},
        ]
        km.get_modules_for_remove = lambda name: [f"{name}-headers"]
        args = argparse.Namespace(name="linux-big72", yes=True, json=False)
        err = io.StringIO()
        with (
            patch.object(kernel_cli, "KernelManager", return_value=km),
            patch.object(kernel_cli, "run_pamac") as pamac,
            redirect_stdout(io.StringIO()),
            redirect_stderr(err),
        ):
            code = kernel_cli._remove(args)
        self.assertNotEqual(code, 0)
        pamac.assert_not_called()
        self.assertIn("running kernel", err.getvalue())


class TestBigKernel(unittest.TestCase):
    """linux-big: fixed name, "-big" release suffix, strict module plan."""

    def _km(self, tmp: Path, installed: dict[str, str], modules: dict[str, str]):
        """KernelManager over a fake /usr/lib/modules ({kver: pkgbase})."""
        from core.kernel_manager import KernelManager

        for kver, pkgbase in modules.items():
            d = tmp / kver
            d.mkdir(parents=True)
            (d / "vmlinuz").write_text("")
            if pkgbase:
                (d / "pkgbase").write_text(pkgbase)
        pm = MagicMock()
        pm.get_installed_packages.return_value = [
            {"name": n, "version": v} for n, v in installed.items()
        ]
        km = KernelManager(package_manager=pm)
        km._modules_dir = tmp
        km._lts_versions = ["618", "612"]
        return km

    def _nvidia_machine(self, tmp: Path, driver="nvidia-open"):
        installed = {
            "linux71": "7.1.8-1",
            "linux71-headers": "7.1.8-1",
            f"linux71-{driver}": "7.1.8-1",
            "nvidia-utils": "580.95.05-1",
        }
        km = self._km(tmp, installed, {"7.1.8-1-MANJARO": "linux71"})
        km.get_running_kernel = lambda: "7.1.8-1-MANJARO"
        return km

    def test_listed_only_when_in_repos(self):
        with TemporaryDirectory() as t:
            km = self._km(Path(t), {}, {})
            km._search_kernel_packages = lambda _p: [
                {
                    "name": "linux-big73",
                    "version": "7.3.1-2",
                    "repository": "community-testing",
                },
                {"name": "linux612", "version": "6.12.1-1", "repository": "core"},
            ]
            big = [k for k in km.get_available_kernels() if k["name"] == "linux-big73"]
            self.assertEqual(big[0]["version"], "7.3.1-2")
            self.assertTrue(big[0]["big"])

            km._search_kernel_packages = lambda _p: [
                {"name": "linux612", "version": "6.12.1-1", "repository": "core"}
            ]
            names = {k["name"] for k in km.get_available_kernels()}
            self.assertNotIn("linux-big73", names)

    def test_same_package_in_two_repos_listed_once(self):
        """testing + stable: only the one pacman -S would install (first)."""
        with TemporaryDirectory() as t:
            km = self._km(Path(t), {}, {})
            km._search_kernel_packages = lambda _p: [
                {
                    "name": "linux-big73",
                    "version": "7.3.2-1",
                    "repository": "community-testing",
                },
                {
                    "name": "linux-big73",
                    "version": "7.3.1-1",
                    "repository": "community-stable",
                },
            ]
            big = [k for k in km.get_available_kernels() if k["name"] == "linux-big73"]
        self.assertEqual(len(big), 1)
        self.assertEqual(big[0]["version"], "7.3.2-1")

    def test_search_recognizes_linux_big_name(self):
        from core.kernel_manager import KernelManager

        km = KernelManager(package_manager=MagicMock())
        for kernel in ("linux-big72", "linux-big73"):
            self.assertTrue(km._is_kernel_package(kernel))
        for not_a_kernel in (
            "linux-big",  # the metapackage that follows the current series
            "linux-big-headers",
            "linux-big73-headers",
            "linux-big73-nvidia-open",
            "linux-big-bbswitch",
        ):
            self.assertFalse(km._is_kernel_package(not_a_kernel))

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
        from core.kernel_manager import RunningKernel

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
        from core.kernel_manager import RunningKernel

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
        from core.kernel_manager import RunningKernel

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

    def test_a_series_is_planned_with_its_own_modules(self):
        """Installing linux-big73 from linux-big72 maps the modules across."""
        from core import kernel_manager

        installed = {
            "linux-big72": "7.2.15-1",
            "linux-big72-headers": "7.2.15-1",
            "linux-big72-nvidia-open": "615.71.09-7021501",
            "linux-big72-zfs": "2.4.4-7021501",
        }
        with TemporaryDirectory() as t:
            km = self._km(Path(t), installed, {"7.2.15-1-big": "linux-big72"})
            km.get_running_kernel = lambda: "7.2.15-1-big"
            km._pacman_resolve_error = staticmethod(lambda _p: None)
            repo = {
                "linux-big73",
                "linux-big73-headers",
                "linux-big73-nvidia-open",
                "linux-big73-zfs",
            }
            with patch.object(
                kernel_manager, "fetch_repo_package_set", return_value=repo
            ):
                plan = km.plan_kernel_install("linux-big73")
        self.assertTrue(plan.allowed)
        self.assertEqual(
            plan.packages,
            [
                "linux-big73",
                "linux-big73-headers",
                "linux-big73-nvidia-open",
                "linux-big73-zfs",
            ],
        )

    def test_installed_outside_repos_is_local_not_obsolete(self):
        from core.kernel_manager import KernelManager

        with TemporaryDirectory() as t:
            km = self._km(
                Path(t),
                {"linux-big": "7.2.7-2", "linux612": "6.12.1-1"},
                {"7.2.7-2-big": "linux-big", "6.12.1-1-MANJARO": "linux612"},
            )
            km.get_running_kernel = lambda: "6.12.1-1-MANJARO"
            km._search_kernel_packages = lambda _p: [
                {"name": "linux612", "version": "6.12.1-1", "repository": "core"}
            ]
            available = km.get_available_kernels()
            obsolete = KernelManager.compute_obsolete_kernels(
                km.get_installed_kernels(), available, "linux612"
            )
        big = next(k for k in available if k["name"] == "linux-big")
        self.assertEqual(big["source"], "local")
        self.assertEqual(obsolete, [])

    @staticmethod
    def _pacman(returncode: int, stdout: str = "", stderr: str = ""):
        """Fake ``subprocess.run`` result of ``pacman -Sp``."""
        return MagicMock(returncode=returncode, stdout=stdout, stderr=stderr)

    @patch("core.kernel_manager.subprocess.run")
    @patch("core.kernel_manager.fetch_repo_package_set")
    def test_plan_installs_kernel_headers_and_matching_nvidia(self, repo, run):
        repo.return_value = {"linux-big", "linux-big-headers", "linux-big-nvidia-open"}
        run.return_value = self._pacman(
            0,
            "linux-big 7.2.7-2\nlinux-big-headers 7.2.7-2\n"
            "linux-big-nvidia-open 7.2.7-2\n",
        )
        with TemporaryDirectory() as t:
            km = self._nvidia_machine(Path(t))
            plan = km.plan_kernel_install("linux-big")
        self.assertTrue(plan.allowed, plan.blocked_reason)
        self.assertEqual(
            plan.packages, ["linux-big", "linux-big-headers", "linux-big-nvidia-open"]
        )

    @patch("core.kernel_manager.fetch_repo_package_set")
    def test_missing_nvidia_module_blocks_install(self, repo):
        repo.return_value = {"linux-big", "linux-big-headers", "linux-big-nvidia-open"}
        with TemporaryDirectory() as t:
            km = self._nvidia_machine(Path(t), driver="nvidia-580xx")
            plan = km.plan_kernel_install("linux-big")
        self.assertFalse(plan.allowed)
        self.assertIn("linux-big-nvidia-580xx", plan.blocked_reason)

    @patch("core.kernel_manager.fetch_repo_package_set")
    def test_broadcom_and_bbswitch_follow_the_current_kernel(self, repo):
        repo.return_value = {"linux-big", "linux-big-headers", "linux-big-broadcom-wl"}
        with TemporaryDirectory() as t:
            installed = {
                "linux71": "7.1.8-1",
                "linux71-broadcom-wl": "1",
                "linux71-bbswitch": "1",
            }
            km = self._km(Path(t), installed, {"7.1.8-1-MANJARO": "linux71"})
            km.get_running_kernel = lambda: "7.1.8-1-MANJARO"
            plan = km.plan_kernel_install("linux-big")
        self.assertFalse(plan.allowed)  # bbswitch has no linux-big build
        self.assertIn("linux-big-bbswitch", plan.blocked_reason)

    @patch("core.kernel_manager.subprocess.run")
    @patch("core.kernel_manager.fetch_repo_package_set")
    def test_resolvable_set_is_offered(self, repo, run):
        """pacman -Sp resolves the set: installation is allowed."""
        repo.return_value = {"linux-big", "linux-big-headers", "linux-big-nvidia-open"}
        run.return_value = self._pacman(
            0,
            "linux-big 7.2.7-3\nlinux-big-headers 7.2.7-3\n"
            "linux-big-nvidia-open 7.2.7-3\n",
        )
        with TemporaryDirectory() as t:
            plan = self._nvidia_machine(Path(t)).plan_kernel_install("linux-big")
        self.assertTrue(plan.allowed, plan.blocked_reason)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:4], ["pacman", "-Sp", "--print-format", "%n %v"])
        self.assertEqual(
            cmd[4:], ["linux-big", "linux-big-headers", "linux-big-nvidia-open"]
        )

    @patch("core.kernel_manager.subprocess.run")
    @patch("core.kernel_manager.fetch_repo_package_set")
    def test_unresolvable_set_is_blocked(self, repo, run):
        """Repo has linux-big 7.2.7-3 but the module is still for 7.2.7-2."""
        repo.return_value = {"linux-big", "linux-big-headers", "linux-big-nvidia-open"}
        run.return_value = self._pacman(
            1,
            stderr=(
                "error: failed to prepare transaction "
                "(could not satisfy dependencies)\n"
                ":: unable to satisfy dependency 'linux-big=7.2.7-2' "
                "required by linux-big-nvidia-open\n"
            ),
        )
        with TemporaryDirectory() as t:
            plan = self._nvidia_machine(Path(t)).plan_kernel_install("linux-big")
        self.assertFalse(plan.allowed)
        self.assertIn("still being published", plan.blocked_reason)
        self.assertIn("linux-big=7.2.7-2", plan.blocked_reason)

    @patch("core.kernel_manager.fetch_repo_package_set")
    def test_headers_always_required(self, repo):
        repo.return_value = {"linux-big"}
        with TemporaryDirectory() as t:
            km = self._km(Path(t), {}, {})
            km.get_running_kernel = lambda: "x"
            plan = km.plan_kernel_install("linux-big")
        self.assertFalse(plan.allowed)
        self.assertIn("linux-big-headers", plan.blocked_reason)

    def test_other_kernel_names_the_drivers_it_lacks(self):
        nvidia = {"linux71": "7.1.8-1", "linux71-nvidia-open": "1"}
        wifi = {"linux71": "7.1.8-1", "linux71-broadcom-wl": "1"}
        headers = "linux618-headers"
        extra = {"linux71-zfs": "1", "linux71-virtualbox-host-modules": "1"}
        damaged = "error: database 'extra' is not valid\n"
        # Installed, offered by the repositories, pacman's errors, named.
        cases = {
            "nvidia missing": (nvidia, [headers], "", "linux618-nvidia-open"),
            "wifi missing": (wifi, [headers], "", "linux618-broadcom-wl"),
            "no module package at all": (wifi, [], "", "linux618-broadcom-wl"),
            "in the plan": (nvidia, [headers, "linux618-nvidia-open"], "", ""),
            "no driver": ({"linux71": "7.1.8-1", **extra}, [headers], "", ""),
            "installed already": (
                {**wifi, "linux618-broadcom-wl": "1"},
                [headers],
                "",
                "",
            ),
            "dkms builds it": ({**nvidia, "nvidia-dkms": "1"}, [headers], "", ""),
            "dkms without headers": (
                {**nvidia, "nvidia-open-dkms": "1"},
                [],
                "",
                "linux618-nvidia-open",
            ),
            "dkms of another driver": (
                {**wifi, "nvidia-open-dkms": "1"},
                [headers],
                "",
                "linux618-broadcom-wl",
            ),
            "repositories unread": (nvidia, [headers], damaged, "'extra'"),
        }
        for name, (installed, offered, errors, named) in cases.items():
            result = self._pacman(0 if offered else 1, "\n".join(offered), errors)
            with (
                self.subTest(name),
                TemporaryDirectory() as t,
                patch("core.kernel_manager.subprocess.run", return_value=result),
                patch("core.package_manager._PACMAN_SYNC_DIR", Path(t) / "sync"),
            ):
                modules = {"7.1.8-1-MANJARO": "linux71"}
                km = self._km(Path(t) / "modules", installed, modules)
                km.get_running_kernel = lambda: "7.1.8-1-MANJARO"
                plan = km.plan_kernel_install("linux618")
                self.assertTrue(plan.allowed)
                self.assertIn(named, plan.warning)
                self.assertEqual(bool(plan.warning), bool(named), plan.warning)
                if errors:
                    self.assertNotIn("linux618-nvidia-open", plan.warning)

    def test_install_command_keeps_current_kernel(self):
        with TemporaryDirectory() as t:
            km = self._km(Path(t), {}, {})
            with patch.object(km, "run_pamac_installer") as pamac:
                km.install_kernel(
                    {"name": "linux-big"}, packages=["linux-big", "linux-big-headers"]
                )
        self.assertEqual(pamac.call_args.args[0], ["linux-big", "linux-big-headers"])
        self.assertNotIn("remove", pamac.call_args.kwargs)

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
            self.assertEqual(km.get_modules_for_remove("linux72"), ["linux72-headers"])
            self.assertEqual(
                sorted(km.get_modules_for_remove("linux-big")),
                ["linux-big-headers", "linux-big-nvidia-open"],
            )

    def test_removal_of_plain_linux_takes_only_its_modules(self):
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
            self.assertEqual(km.get_modules_for_remove("linux"), modules)

    def test_removal_keeps_the_meta_packages(self):
        installed = dict.fromkeys(
            ["linux-lts", "linux-lts-headers", "linux-lts-meta", "linux-lts-zfs-meta"],
            "6.18.8-1",
        )
        with TemporaryDirectory() as t:
            km = self._km(Path(t), installed, {"6.18.8-1-lts": "linux-lts"})
            self.assertEqual(
                km.get_modules_for_remove("linux-lts"), ["linux-lts-headers"]
            )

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
                km.get_modules_for_remove("linux-big"),
                ["linux-big-headers", "linux-big-xone"],
            )

    def test_bigcommunity_badge_and_group(self):
        from ui.kernel_card_builder import classify_kernel

        info = classify_kernel({"name": "linux-big", "big": True})
        self.assertTrue(info.is_big)
        self.assertIn(("BigLinux", "accent"), info.badge_entries)


if __name__ == "__main__":
    unittest.main()
