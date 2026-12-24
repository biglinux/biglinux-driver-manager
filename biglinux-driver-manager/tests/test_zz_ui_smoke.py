"""Headless UI smoke tests using fake gi bindings."""

from __future__ import annotations

import importlib
import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(__file__))
APP_DIR = os.path.join(
    os.path.dirname(__file__), "..", "usr", "share", "big-driver-manager"
)
sys.path.insert(0, APP_DIR)

from gi_fakes import install_fake_gi, reload_ui_modules

install_fake_gi()


def make_item(
    name: str,
    *,
    package: str | None = None,
    description: str = "",
    category: str = "wifi",
    detected: bool = False,
    installed: bool = False,
    compatible: bool = False,
    device_has_driver: bool = True,
    detected_device_name: str | None = None,
):
    return SimpleNamespace(
        name=name,
        package=package or name,
        description=description,
        category=category,
        detected=detected,
        installed=installed,
        compatible=compatible,
        device_has_driver=device_has_driver,
        detected_device_name=detected_device_name,
    )


class ProgressSpy:
    def __init__(self) -> None:
        self.statuses = []
        self.output = []
        self.success = []
        self.errors = []
        self.shown = []

    def show_progress(self, title, message="") -> None:
        self.shown.append((title, message))

    def set_status(self, text) -> None:
        self.statuses.append(text)

    def append_terminal_output(self, line) -> None:
        self.output.append(line)

    def show_success(self, message) -> None:
        self.success.append(message)

    def show_error(self, message) -> None:
        self.errors.append(message)


class RebootRoot:
    def __init__(self) -> None:
        self.reboot_shown = False
        self._show_all_switch = SimpleNamespace(
            set_active=lambda value: setattr(self, "show_all_active", value)
        )

    def show_reboot_banner(self) -> None:
        self.reboot_shown = True


class TestStyleAndProgressSmoke(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_style_manager_base_section_and_progress_dialog(self):
        style_mod = importlib.import_module("utils.style_manager")
        style_mod.StyleManager._instance = None
        style_mod.StyleManager._provider = None

        manager = style_mod.StyleManager.get_default()
        self.assertTrue(manager.load_styles())
        self.assertTrue(manager.reload_styles())
        manager.unload_styles()
        self.assertIsNone(style_mod.StyleManager._provider)

        with patch.object(style_mod.Gdk.Display, "get_default", return_value=None):
            self.assertFalse(manager.load_styles())

        base_page = importlib.import_module("ui.base_page")
        section = base_page.BaseSection()
        section._show_loading()
        section._on_loading_timeout()
        # Compare with the translated string: the suite runs in any locale
        from utils.i18n import _

        self.assertEqual(
            section._loading_label.get_text(),
            _("This is taking longer than usual…"),
        )
        badge = section._create_badge("LTS", "success")
        self.assertIsNotNone(badge)
        section._hide_loading()
        self.assertIsNone(section._loading_box)

        progress_mod = importlib.import_module("ui.progress_dialog")
        gtk = importlib.import_module("gi.repository.Gtk")

        dialog = progress_mod.ProgressDialog(gtk.Window())
        dialog.show_progress("Installing", "Please wait...")
        dialog.set_status("Continue in the Pamac window")
        dialog.append_terminal_output("error: disk full")
        self.assertEqual(
            dialog._status_label.get_text(), "Continue in the Pamac window"
        )
        self.assertIn("disk full", dialog._terminal_buffer.text)
        self.assertEqual(dialog._get_line_tag("warning: foo"), "warning")
        dialog.show_success("done")
        self.assertTrue(dialog._close_btn.get_visible())


class TestCountedText(unittest.TestCase):
    """Counts read as English does (the suite runs with LANGUAGE=C), and the
    Home card lists the installed recommendations in every state."""

    def setUp(self):
        reload_ui_modules()

    def test_home_lists_installed_recommendations(self):
        home_mod = importlib.import_module("ui.home_page")
        page = home_mod.HomePage(lambda _page: None, MagicMock())
        mesa = {"name": "mesa", "short": "OpenGL"}
        vulkan = {"name": "vulkan-radeon", "short": "Vulkan"}

        def installed_names():
            return [
                row.get_first_child().get_next_sibling().get_first_child().get_label()
                for row in page._rec_installed_box._children[1:]
            ]

        page.set_video_recommendations([], [mesa], "AMD")
        self.assertEqual(
            page._rec_desc.get_text(),
            "The recommended video package for your AMD hardware is installed.",
        )
        self.assertTrue(page._rec_toggle_btn.get_visible())
        self.assertEqual(installed_names(), ["mesa"])

        page.set_video_recommendations([vulkan], [mesa], "AMD")
        self.assertEqual(
            page._rec_desc.get_text(), "1 of 2 recommended packages is not installed."
        )
        # The install completes and the refresh finds everything installed.
        page.set_video_recommendations([], [mesa, vulkan], "AMD")
        self.assertEqual(
            page._rec_desc.get_text(),
            "All 2 recommended video packages for your AMD hardware are installed.",
        )
        self.assertEqual(installed_names(), ["mesa", "vulkan-radeon"])
        self.assertIsNone(page._rec_rows_box.get_first_child())

    def test_category_counts(self):
        category_mod = importlib.import_module("ui.category_page")
        section = printer_section(
            category_mod,
            [
                make_item(
                    "rtl8821ce", category="wifi", detected=True, device_has_driver=False
                )
            ],
        )
        self.assertEqual(
            section._status_label.get_text(), "1 driver · 1 detected · 0 installed"
        )


class TestHomePageSmoke(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_home_page_updates_cards_alerts_and_install_flows(self):
        home_mod = importlib.import_module("ui.home_page")
        page = home_mod.HomePage(lambda _page: None, MagicMock())

        working = make_item(
            "rtl8xxxu",
            description="Wireless driver",
            category="wifi",
            detected=True,
            device_has_driver=True,
            detected_device_name="Realtek RTL8192",
        )
        needed = make_item(
            "rtl8852au",
            description="USB wireless driver",
            category="wifi",
            detected=True,
            device_has_driver=False,
            detected_device_name="Realtek RTL8852AU",
        )
        page.set_driver_suggestions([working, needed])
        # Hardware already driven by the kernel gets no third-party suggestion;
        # only the device without a driver raises an alert.
        self.assertFalse(hasattr(page, "_sug_card"))
        self.assertEqual(len(page._alerts), 1)
        self.assertIn("Realtek RTL8852AU", page._alerts[0]["message"])
        self.assertNotIn("Realtek RTL8192", page._alerts[0]["message"])

        page.set_video_recommendations(
            missing=[{"name": "vulkan-radeon", "short": "AMD Vulkan", "cat": "Vulkan"}],
            installed=[{"name": "lib32-mesa", "short": "32-bit OpenGL"}],
            vendor_names="AMD",
        )
        self.assertTrue(page._rec_card.get_visible())
        page._on_rec_toggle(page._rec_toggle_btn)
        self.assertTrue(page._rec_revealer.get_reveal_child())

        page.add_alert("Kernel obsolete", action_label="Manage", action_page="kernel")
        page.update_banner()
        self.assertTrue(page._content_box.get_visible())

        # A refresh repopulates the dashboard: alerts must not pile up
        page.clear_alerts()
        self.assertEqual(page._alerts, [])

        progress = ProgressSpy()
        page.set_progress_dialog(progress)
        installer = MagicMock()
        installer.last_error_hint = None
        installer.run_pamac_installer.side_effect = (
            lambda *_a, complete_callback=None, **_k: complete_callback(True)
        )
        page._installer = installer

        page._on_rec_install_confirm(None, "install", ["vulkan-radeon"])
        installer.run_pamac_installer.assert_called_once()
        self.assertEqual(
            installer.run_pamac_installer.call_args.args[0], ["vulkan-radeon"]
        )
        self.assertTrue(progress.success)
        self.assertFalse(page._rec_card.get_visible())

        button = MagicMock()
        page._on_single_install_confirm(None, "install", "rtl8xxxu", button)
        self.assertEqual(installer.run_pamac_installer.call_count, 2)
        button.set_label.assert_called()

        # A failure shows the known cause instead of a generic message
        installer.last_error_hint = "Package not available in the enabled repositories."
        installer.run_pamac_installer.side_effect = (
            lambda *_a, complete_callback=None, **_k: complete_callback(False)
        )
        page._on_single_install_confirm(None, "install", "missing-pkg", MagicMock())
        self.assertIn("enabled repositories", progress.errors[-1])


class TestCategorySectionSmoke(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_category_section_covers_flat_grouped_and_actions(self):
        category_mod = importlib.import_module("ui.category_page")
        section = category_mod.CategorySection(
            title="Wi-Fi",
            description="Wireless drivers",
            icon_name="network-wireless-symbolic",
            category_id="wifi",
        )

        section.show_network_scan()
        self.assertTrue(section._net_scan_box.get_visible())
        section.hide_network_scan()

        flat_items = [
            make_item(
                f"wifi-driver-{index}",
                description="Wireless support",
                detected=index < 2,
                installed=index == 1,
                detected_device_name="USB Wi-Fi" if index == 0 else None,
            )
            for index in range(6)
        ]
        section.set_items(flat_items)
        self.assertFalse(section._is_grouped)
        self.assertTrue(section._search_entry.get_visible())
        section._search_entry.set_text("wifi-driver-0")
        section._apply_search_filter()
        section.set_show_all(True)

        progress = ProgressSpy()
        section.progress_dialog = progress
        section._installer = MagicMock()

        section._on_install_response(None, "install", flat_items[0])
        section._installer.install_package.assert_called_once()
        section._on_remove_response(None, "remove", flat_items[1])
        section._installer.remove_package.assert_called_once()

        root = RebootRoot()
        section.get_root = lambda: root
        section._request_refresh = MagicMock()
        section._on_complete(flat_items[0], True, None)
        self.assertTrue(root.reboot_shown)
        section._request_refresh.assert_called_once()

        grouped = category_mod.CategorySection(
            title="Printers",
            description="Printer drivers",
            icon_name="printer-symbolic",
            category_id="printer",
        )
        grouped_items = []
        for prefix in ("brother", "epson", "canon", "hp"):
            for idx in range(6):
                grouped_items.append(
                    make_item(
                        f"{prefix}-driver-{idx}",
                        category="printer",
                        detected=idx == 0,
                        installed=idx == 1,
                    )
                )
        # Detected by model: ahead of brother-driver-0, detected by brand.
        grouped_items[5].detected = True
        grouped_items[5].detected_device_name = "Brother DCP-1510"
        grouped.set_items(grouped_items)
        self.assertTrue(grouped._is_grouped)
        rows = next(r for _, brand, r in grouped._brand_expanders if brand == "Brother")
        self.assertEqual(
            [item.name for _, item in rows[:2]],
            ["brother-driver-5", "brother-driver-0"],
        )
        grouped.get_root = lambda: root
        grouped._on_show_all_request(None)
        self.assertTrue(getattr(root, "show_all_active", False))
        grouped.show_error("boom")
        self.assertTrue(grouped._empty_status.get_visible())


class TestInstalledAndDriversHubSmoke(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_installed_page(self):
        from core.gpu_drivers import VideoDriver

        installed_mod = importlib.import_module("ui.installed_page")
        page = installed_mod.InstalledPage()
        module = make_item(
            "rtl8xxxu",
            description="Wi-Fi driver",
            category="wifi",
            detected=True,
            installed=True,
            detected_device_name="RTL8192",
        )
        firmware = make_item(
            "bt-firmware",
            description="Bluetooth firmware",
            category="bluetooth",
            installed=True,
        )
        printer = make_item(
            "brlaser",
            description="Brother printer driver",
            category="printer",
            installed=True,
            detected=True,
            detected_device_name="Brother DCP",
        )
        page.set_installed_data(
            modules=[module],
            firmware=[firmware],
            printers=[printer],
            scanners=[],
            kernels=[{"name": "linux612", "version": "6.12.10-1"}],
            running_kernel="linux612",
            video_drivers=[
                VideoDriver(
                    name="video-nvidia", branch="current", info="NVIDIA", installed=True
                )
            ],
            mesa_drivers=[
                {
                    "id": "stable",
                    "name": "Mesa Stable",
                    "installed": True,
                    "active": True,
                }
            ],
        )
        self.assertTrue(page._summary_label.get_visible())
        # The driver reads as people name it, not as a configuration name.
        video = next(i for i in page._groups["video"] if i["kind"] == "video_driver")
        title, subtitle = page._describe_item(video)
        self.assertEqual(
            title, VideoDriver(name="video-nvidia", branch="current").display_name
        )
        self.assertNotIn("MHWD", subtitle)

        progress = ProgressSpy()
        page.progress_dialog = progress
        page._installer = MagicMock()
        page._on_remove_response(None, "remove", module)
        page._installer.remove_package.assert_called_once()

        root = RebootRoot()
        page.get_root = lambda: root
        page._request_refresh = MagicMock()
        page._on_complete(module, True, None)
        self.assertTrue(root.reboot_shown)
        page._request_refresh.assert_called_once()

    def test_a_failed_transaction_still_refreshes_the_page(self):
        category = importlib.import_module("ui.category_page").CategorySection(
            title="Ethernet", description="", icon_name="n", category_id="ethernet"
        )
        installed = importlib.import_module("ui.installed_page").InstalledPage()
        module = make_item("r8101", description="", category="ethernet")
        for page in (category, installed):
            with self.subTest(page=type(page).__name__):
                page.progress_dialog = ProgressSpy()
                page._request_refresh = MagicMock()
                page._on_complete(module, False, "hint")
                page._request_refresh.assert_called_once()


class TestKernelMesaWindowAndApplicationSmoke(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_running_card_shows_installed_version(self):
        # The repositories already offer the next release candidate.
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        running = {
            "name": "linux-big",
            "version": "7.4.0rc2-1",
            "installed_version": "7.3.1-1",
            "installed": True,
        }
        section.set_preloaded_data([running], "linux-big", [])

        def texts(widget):
            found = [getattr(widget, "_text", None)]
            for child in getattr(widget, "_children", []):
                found.extend(texts(child))
            return [text for text in found if isinstance(text, str)]

        shown = " ".join(texts(section._running_box))
        self.assertIn("7.3.1-1", shown)
        self.assertNotIn("7.4.0rc2", shown)

    def test_kernel_mesa_window_settings_and_application(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        kernels = [
            {
                "name": "linux612",
                "version": "6.12.10-1",
                "installed": True,
                "lts": True,
            },
            {"name": "linux66", "version": "6.6.70-1", "installed": True, "lts": True},
            {"name": "linux619", "version": "6.19.1-1", "installed": False},
            {
                "name": "linux619-xanmod",
                "version": "6.19.1-1",
                "installed": False,
                "xanmod": True,
            },
            {
                "name": "linux612-rt",
                "version": "6.12.10-rt1",
                "installed": False,
                "rt": True,
            },
        ]
        obsolete = [{"name": "linux66", "version": "6.6.70-1", "obsolete": True}]
        section.set_preloaded_data(kernels, "linux612", obsolete)
        self.assertTrue(section._running_box.get_visible())
        self.assertTrue(section._obsolete_box.get_visible())

        progress = ProgressSpy()
        section.progress_dialog = progress
        section.kernel_manager = MagicMock()
        root = RebootRoot()
        section.get_root = lambda: root

        section._on_install_response(
            None,
            "install",
            {"name": "linux619"},
            ["linux619", "linux619-headers"],
        )
        section.kernel_manager.install_kernel.assert_called_once()
        section._install_complete(True, None)
        self.assertTrue(root.reboot_shown)

        root.reboot_shown = False
        section._on_remove_response(
            None,
            "remove",
            obsolete,
            ["linux66"],
        )
        section.kernel_manager.remove_kernels.assert_called_once()
        self.assertEqual(
            section.kernel_manager.remove_kernels.call_args.args[0], obsolete
        )
        section.kernel_manager.remove_kernels.call_args.kwargs["complete_callback"](
            True
        )
        self.assertEqual(len(progress.success), 2)
        self.assertTrue(root.reboot_shown)
        section._op_status("half")
        section._op_output("line")
        self.assertTrue(progress.statuses)
        self.assertTrue(progress.output)

        mesa_mod = importlib.import_module("ui.mesa_page")
        from core.gpu_drivers import VideoDriver

        with patch.object(
            mesa_mod.MesaSection, "_detect_virtual_machine", return_value=False
        ):
            mesa = mesa_mod.MesaSection()
        mesa.pkg_manager = MagicMock()
        mesa.pkg_manager.is_package_installed.side_effect = lambda name: (
            name in {"lib32-mesa"}
        )
        drivers = [
            {"id": "stable", "name": "mesa", "detect_package": "mesa", "active": True},
            {
                "id": "tkg-stable",
                "name": "mesa-tkg-stable",
                "detect_package": "mesa-tkg-stable",
                "active": False,
            },
        ]
        gpu_info = {
            "nvidia_loaded": True,
            "nvidia_pkg": True,
            "gpus": [
                {"name": "NVIDIA GeForce RTX 5070", "nvidia": True},
                {"name": "Intel Arc A770", "nvidia": False, "intel_gen": 12},
                {"name": "AMD Radeon 780M", "nvidia": False},
            ],
        }
        video_drivers = [
            VideoDriver(
                name="video-nvidia",
                version="570.86",
                installed=True,
                compatible=True,
                recommended=True,
                branch="current",
            ),
            VideoDriver(
                name="video-nvidia-580xx",
                version="580.95",
                compatible=True,
                branch="580xx",
            ),
            VideoDriver(
                name="video-virtualmachine",
                free_driver=True,
                compatible=True,
                packages=("qemu-guest-agent",),
            ),
        ]
        mesa.set_preloaded_data(drivers, gpu_info, video_drivers)
        self.assertTrue(mesa._mesa_card.get_visible())
        mesa.set_show_all(True)
        mesa.progress_dialog = progress
        mesa.get_root = lambda: root
        root.reboot_shown = False
        mesa._mesa_complete(True, None)
        self.assertTrue(root.reboot_shown)
        mesa._op_status("installing")
        mesa._op_output("mesa line")
        self.assertGreaterEqual(len(progress.output), 2)

        window_mod = importlib.import_module("ui.window")
        app = SimpleNamespace(add_action=MagicMock())
        with (
            patch.object(window_mod.GLib, "idle_add", return_value=1),
            patch.object(
                window_mod.MesaSection, "_detect_virtual_machine", return_value=False
            ),
        ):
            win = window_mod.KernelManagerWindow(application=app)

        db = SimpleNamespace(
            modules=[make_item("rtl8xxxu", category="wifi", detected=True)],
            firmware=[make_item("bt-firmware", category="bluetooth", detected=True)],
            printers=[make_item("brlaser", category="printer", detected=True)],
            scanners=[make_item("sane-airscan", category="scanner", detected=False)],
            get_modules_by_category=lambda category: [
                item
                for item in [make_item("rtl8xxxu", category="wifi", detected=True)]
                if item.category == category
            ],
            get_firmware_by_category=lambda category: [
                item
                for item in [
                    make_item("bt-firmware", category="bluetooth", detected=True),
                    make_item("scan-firmware", category="scanner", detected=False),
                ]
                if item.category == category
            ],
        )
        win.mesa_section.pkg_manager = MagicMock()
        win.mesa_section.pkg_manager.is_package_installed.return_value = False
        win._populate_category_sections(db, {"wifi"})
        win._populate_home_dashboard(
            gpu_info,
            [{"id": "stable", "active": True}],
            obsolete,
            db,
            installed_pkgs=set(),
        )
        win._show_all_switch.set_active(True)
        self.assertTrue(win._show_all_label.get_label())
        self.assertTrue(
            win._on_key_pressed(None, window_mod.Gdk.KEY_Escape, None, None)
        )
        win.show_reboot_banner()
        self.assertTrue(win._reboot_banner._revealed)
        win._on_about_activated(None, None)

        reload_ui_modules()
        app_mod = importlib.import_module("ui.application")
        with (
            tempfile.TemporaryDirectory() as tmpdir,
            patch.object(app_mod, "CONFIG_DIR", tmpdir),
            patch.object(
                app_mod, "SETTINGS_FILE", os.path.join(tmpdir, "settings.json")
            ),
        ):
            settings = app_mod.SettingsManager()
            self.assertEqual(
                settings._sanitize_settings(
                    {
                        "window_width": 1200,
                        "window_height": 800,
                        "window_maximized": True,
                        "custom": "x",
                        "bad_int": "oops",
                    }
                )["custom"],
                "x",
            )
            self.assertTrue(settings.update(window_width=1280))
            self.assertEqual(app_mod.SettingsManager().get("window_width"), 1280)

        fake_style = SimpleNamespace(load_styles=lambda: True)
        fake_window = MagicMock()
        fake_window.is_maximized.return_value = False
        fake_window.get_width.return_value = 1024
        fake_window.get_height.return_value = 768
        with (
            patch.object(app_mod.StyleManager, "get_default", return_value=fake_style),
            patch.object(
                app_mod.Gdk.Display,
                "get_default",
                return_value=app_mod.Gdk.Display.get_default(),
            ),
            patch.object(app_mod, "KernelManagerWindow", return_value=fake_window),
        ):
            app_instance = app_mod.KernelManagerApplication()
            app_instance.settings_manager = MagicMock()
            app_instance.settings_manager.get.side_effect = lambda key, default=None: {
                "window_width": 900,
                "window_height": 700,
                "window_maximized": True,
            }.get(key, default)
            app_instance.on_activate(app_instance)
            fake_window.set_default_size.assert_called_with(900, 700)
            fake_window.maximize.assert_called_once()
            # Single instance: a second activation raises the existing window
            app_instance._active_window = fake_window
            app_mod.KernelManagerWindow.reset_mock()
            app_instance.on_activate(app_instance)
            app_mod.KernelManagerWindow.assert_not_called()
            fake_window.present.assert_called()
            self.assertFalse(app_instance._on_window_close(fake_window))
            app_instance.settings_manager.update.assert_called_once_with(
                window_maximized=False, window_width=1024, window_height=768
            )


def build_window(window_mod):
    """The main window with detection deferred, as the smoke test builds it."""
    app = SimpleNamespace(add_action=MagicMock())
    with (
        patch.object(window_mod.GLib, "idle_add", return_value=1),
        patch.object(
            window_mod.MesaSection, "_detect_virtual_machine", return_value=False
        ),
    ):
        return window_mod.KernelManagerWindow(application=app)


class TestWindowLayout(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_narrow_breakpoints_collapse_sidebar(self):
        # Adwaita applies only the last matching breakpoint, so each one must
        # collapse the split view or the sidebar returns below its width.
        window_mod = importlib.import_module("ui.window")
        win = build_window(window_mod)
        breakpoints = win.breakpoints
        self.assertGreaterEqual(len(breakpoints), 2)
        for breakpoint in breakpoints:
            self.assertIn(
                (win._split_view, "collapsed", True),
                getattr(breakpoint, "setters", []),
                breakpoint._kwargs["condition"]._kwargs["text"],
            )


def printer_section(category_mod, items):
    section = category_mod.CategorySection(
        title="Printers",
        description="Printer drivers",
        icon_name="printer-symbolic",
        category_id="printer",
    )
    section.set_items(items)
    return section


def shown_names(section) -> set[str]:
    return {item.name for row, item in section._row_data if row.get_visible()}


class TestCategoryVisibility(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()
        self.category_mod = importlib.import_module("ui.category_page")

    def test_grouped_brand_hides_unrelated_drivers(self):
        # One installed Brother driver must not reveal every Brother driver
        # while the page shows only detected or installed ones.
        items = [
            make_item(f"brother-model-{idx}", category="printer", installed=idx == 0)
            for idx in range(15)
        ] + [make_item(f"epson-model-{idx}", category="printer") for idx in range(10)]
        section = printer_section(self.category_mod, items)
        self.assertTrue(section._is_grouped)
        self.assertEqual(shown_names(section), {"brother-model-0"})
        section.set_show_all(True)
        self.assertEqual(len(shown_names(section)), 25)

    def test_search_reaches_hidden_drivers(self):
        # A page with no compatible driver hides its list; a search must still
        # show the drivers it matches, and say so when it matches none.
        items = [
            make_item(f"scanner-model-{idx}", category="scanner") for idx in range(8)
        ]
        section = printer_section(self.category_mod, items)
        self.assertTrue(section._empty_status.get_visible())

        section._search_entry.set_text("model-3")
        section._apply_search_filter()
        self.assertEqual(shown_names(section), {"scanner-model-3"})
        self.assertTrue(section._list_box.get_visible())
        self.assertFalse(section._empty_status.get_visible())

        section.set_show_all(True)
        self.assertEqual(shown_names(section), {"scanner-model-3"})

        section._search_entry.set_text("no-such-driver")
        section._apply_search_filter()
        self.assertEqual(shown_names(section), set())
        self.assertTrue(section._empty_status.get_visible())
        self.assertFalse(section._list_box.get_visible())
        self.assertFalse(section._empty_show_all_btn.get_visible())

        section._search_entry.set_text("")
        section._apply_search_filter()
        self.assertEqual(len(shown_names(section)), 8)

    def test_grouped_search_reaches_hidden_drivers(self):
        items = [
            make_item(f"brother-model-{idx}", category="printer") for idx in range(15)
        ] + [make_item(f"epson-model-{idx}", category="printer") for idx in range(10)]
        section = printer_section(self.category_mod, items)
        self.assertTrue(section._is_grouped)
        section._search_entry.set_text("epson-model-4")
        section._apply_search_filter()
        self.assertEqual(shown_names(section), {"epson-model-4"})
        self.assertTrue(section._list_box.get_visible())

    def test_error_keeps_retry_over_pending_search(self):
        items = [
            make_item(f"scanner-model-{idx}", category="scanner") for idx in range(8)
        ]
        section = printer_section(self.category_mod, items)
        glib = self.category_mod.GLib
        pending = []
        with (
            patch.object(
                glib,
                "timeout_add",
                side_effect=lambda _ms, callback: pending.append(callback) or 7,
            ),
            patch.object(
                glib, "source_remove", side_effect=lambda _id: pending.clear()
            ),
        ):
            section._search_entry.set_text("no-such-driver")
            section._on_search_changed(section._search_entry)
            section.show_error("boom")
            for callback in pending:
                callback()
        self.assertTrue(section._empty_retry_btn.get_visible())

    def test_hidden_search_filters_nothing(self):
        many = [make_item(f"scanner-model-{i}", category="scanner") for i in range(8)]
        section = printer_section(self.category_mod, many)
        section.set_show_all(True)
        section._search_entry.set_text("model-3")
        section._apply_search_filter()
        # Three drivers after a refresh: no search entry, every driver shown.
        section.set_items(many[:3])
        self.assertFalse(section._search_entry.get_visible())
        self.assertEqual(len(shown_names(section)), 3)

    def test_escape_clears_search(self):
        items = [make_item(f"wifi-model-{idx}", category="wifi") for idx in range(8)]
        section = printer_section(self.category_mod, items)
        section._search_entry.set_text("model-3")
        section._search_entry._emit("stop-search")
        self.assertEqual(section._search_entry.get_text(), "")


class TestOperationsRefreshEveryPage(unittest.TestCase):
    """A finished operation reloads every page, not only the one that ran it."""

    def setUp(self):
        reload_ui_modules()

    def test_kernel_operations_request_refresh(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        section.progress_dialog = ProgressSpy()
        section.get_root = lambda: RebootRoot()
        refresh = MagicMock()
        section.set_refresh_handler(refresh)
        section._install_complete(True, None)
        section._remove_complete("done", False, None)
        section._remove_complete("done", True, None)
        self.assertEqual(refresh.call_count, 3)

    def test_video_operations_request_refresh(self):
        mesa_mod = importlib.import_module("ui.mesa_page")
        with patch.object(
            mesa_mod.MesaSection, "_detect_virtual_machine", return_value=False
        ):
            mesa = mesa_mod.MesaSection()
        mesa.progress_dialog = ProgressSpy()
        mesa.get_root = lambda: RebootRoot()
        mesa.pkg_manager = MagicMock()
        refresh = MagicMock()
        mesa.set_refresh_handler(refresh)
        mesa._mesa_complete(True, None)
        mesa._video_driver_complete("video-nvidia", "remove", True, None)
        mesa._gpu_pkg_complete("cuda", "install", True, None)
        self.assertEqual(refresh.call_count, 3)

    def test_home_install_requests_refresh(self):
        home_mod = importlib.import_module("ui.home_page")
        refresh = MagicMock()
        page = home_mod.HomePage(lambda _page: None, refresh)
        page.set_progress_dialog(ProgressSpy())
        page._on_single_install_done("vulkan-radeon", MagicMock(), True, None)
        page._on_rec_install_done(True, None)
        self.assertEqual(refresh.call_count, 2)

    def test_window_refreshes_after_home_install(self):
        window_mod = importlib.import_module("ui.window")
        win = build_window(window_mod)
        self.assertEqual(win._home._on_refresh, win.refresh_data_async)


class TestFailedOperationEnds(unittest.TestCase):
    """An exception ends the operation: the progress dialog cannot be closed
    while one runs."""

    def setUp(self):
        reload_ui_modules()
        self.base_mod = importlib.import_module("ui.base_page")
        self.video_mod = importlib.import_module("ui.video_problem")

    def test_operation_that_cannot_start(self):
        host = self.base_mod.PackageOperationMixin()
        host.set_progress_dialog(ProgressSpy())
        on_done = MagicMock()
        run = MagicMock(side_effect=RuntimeError("can't start new thread"))
        host.start_package_operation(MagicMock(), "Installing", run, on_done)
        on_done.assert_called_once()
        ok, hint = on_done.call_args.args
        self.assertFalse(ok)
        self.assertIn("can't start new thread", hint)

    def test_repair_that_cannot_be_checked(self):
        ended = threading.Event()
        results = []

        def on_done(ok, hint):
            results.append((ok, hint))
            ended.set()

        check = MagicMock(side_effect=OSError("disk error"))
        self.video_mod._verified(check, "still broken", on_done)(True, None)
        self.assertTrue(ended.wait(5), "never ended")
        self.assertEqual(results, [(False, "disk error")])


class TestVideoProblemDialog(unittest.TestCase):
    """The login dialog lists the repair's steps, in the order they happen."""

    def setUp(self):
        reload_ui_modules()
        path = os.path.join(APP_DIR, "video-problem-dialog.py")
        spec = importlib.util.spec_from_file_location("video_problem_dialog", path)
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)

    def open(self, problem):
        with patch.object(self.module.threading, "Thread"):
            return self.module.VideoProblemWindow(None, problem)

    def steps(self, window) -> list[str]:
        icons = (
            row._children[0]._kwargs["icon_name"] for row in window._steps._children
        )
        return [icon.removesuffix("-symbolic") for icon in icons]

    def test_no_repair_lists_no_repair_steps(self):
        window = self.open("nvidia-failed")
        window._show_driver(None, "", "")
        self.assertEqual(self.steps(window), ["dialog-error"])
        self.assertEqual(window._steps.get_title(), "")
        self.assertTrue(window._primary.get_sensitive())

    def test_mode_setting_steps_in_order(self):
        source = self.module.gpu_fallback.ModesetSource
        edited = source(Path("/etc/modprobe.d/a.conf"), 3, "options")
        boot = source(None, 0, "nvidia_drm.modeset=0")
        last = ["dialog-password", "system-reboot"]
        cases = (
            ("line to edit", [edited], False, ["document-edit", *last]),
            ("rebuild owed", [], True, last),
            ("boot option", [boot], False, ["dialog-warning"]),
            ("nothing left", [], False, []),
        )
        for name, sources, owed, expected in cases:
            with (
                self.subTest(name),
                patch.object(
                    self.module.gpu_fallback, "editable", lambda s: s is edited
                ),
            ):
                window = self.open("nvidia-modeset-off")
                window._show_sources(sources, owed)
                self.assertEqual(self.steps(window), expected)
                self.assertEqual(window._steps.get_visible(), bool(expected))


class TestRebootBanner(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_banner_only_after_boot_changes(self):
        from core.driver_database import FirmwareEntry, PeripheralEntry

        category_mod = importlib.import_module("ui.category_page")
        section = category_mod.CategorySection(
            title="Other", description="", icon_name="printer", category_id="other"
        )
        section.progress_dialog = ProgressSpy()
        mesa = build_mesa(importlib.import_module("ui.mesa_page"))
        mesa.pkg_manager = MagicMock()
        mesa.progress_dialog = ProgressSpy()
        printer = PeripheralEntry(name="brlaser", description="", package="brlaser")
        firmware = FirmwareEntry(
            name="wd719x-firmware", category="other", description="", package="fw"
        )
        cases = (
            ("printer driver", partial(section._on_complete, printer), False),
            ("firmware", partial(section._on_complete, firmware), True),
            ("Vulkan package", partial(mesa._gpu_pkg_complete, "vk", "install"), False),
            (
                "NVIDIA driver",
                partial(mesa._video_driver_complete, "NVIDIA", "install"),
                True,
            ),
        )
        for name, complete, expected in cases:
            root = RebootRoot()
            section.get_root = mesa.get_root = lambda root=root: root
            complete(True, None)
            self.assertEqual(root.reboot_shown, expected, name)

    def test_banner_can_be_dismissed(self):
        win = build_window(importlib.import_module("ui.window"))
        win.show_reboot_banner()
        self.assertTrue(win._reboot_banner.get_revealed())
        win._reboot_banner._emit("button-clicked")
        self.assertFalse(win._reboot_banner.get_revealed())


def detect_without_system(win, window_mod, **failures):
    """Run *win*'s detection on the test thread, every system probe stubbed;
    *failures* name the window's or its module's functions, or KernelManager
    members, that raise."""
    kernels, video = MagicMock(), MagicMock()
    kernels.compute_obsolete_kernels.return_value = []
    gpu = {"nvidia_loaded": False, "nvidia_pkg": False, "gpus": []}
    with ExitStack() as stack:
        for name, value in (
            ("detect_all_devices", list),
            ("fetch_installed_set", set),
            ("fetch_repo_package_set", set),
            ("detect_wired_links", list),
            ("last_sync_age_days", lambda: None),
            ("GpuDriverManager", video),
            ("MesaManager", MagicMock()),
            ("KernelManager", kernels),
            ("PackageManager", MagicMock()),
            ("detect_network_printers", lambda **_: []),
            ("match_firmware", MagicMock()),
            ("update_peripheral_install_status", MagicMock()),
        ):
            stack.enter_context(patch.object(window_mod, name, value))
        stack.enter_context(
            patch.object(window_mod.video_problem, "detect", return_value=None)
        )
        stack.enter_context(
            patch.object(window_mod.MesaSection, "_detect_gpu_info", return_value=gpu)
        )
        stack.enter_context(
            patch.object(
                window_mod.MesaSection, "_detect_virtual_machine", return_value=False
            )
        )
        stack.enter_context(
            patch.object(
                window_mod.DriverDatabase,
                "get_default",
                return_value=window_mod._empty_database_view(),
            )
        )
        for name, error in failures.items():
            target = window_mod if hasattr(window_mod, name) else win
            if name == "compute_obsolete_kernels":
                target = kernels
            elif name == "get_available_kernels":
                target = kernels.return_value
            elif name == "get_video_drivers":
                target = video.return_value
            elif name == "_detect_gpu_info":
                target = window_mod.MesaSection
            stack.enter_context(patch.object(target, name, side_effect=error))
        win._detect_hardware()


class TestDetectionFailure(unittest.TestCase):
    """A failed detection ends in an error with a retry on every page."""

    def setUp(self):
        reload_ui_modules()
        self.window_mod = importlib.import_module("ui.window")

    def test_failures_end_on_every_page(self):
        for failure in ("compute_obsolete_kernels", "_populate_home_dashboard"):
            with self.subTest(failure=failure):
                win = build_window(self.window_mod)
                detect_without_system(
                    win, self.window_mod, **{failure: RuntimeError("boom")}
                )
                self.assertEqual(win._content_state.get_visible_child_name(), "failed")
                win._start_detection = MagicMock()
                [retry] = action_buttons(win._content_state, "Try Again")
                retry._emit("clicked")
                self.assertEqual(win._content_state.get_visible_child_name(), "pages")
                win._start_detection.assert_called_once()

    def shown_state(self, win, page: str) -> str:
        win._select_sidebar_page(page)
        return win._content_state.get_visible_child_name()

    def test_failed_package_list_answers_nowhere(self):
        win = build_window(self.window_mod)
        detect_without_system(
            win, self.window_mod, fetch_installed_set=RuntimeError("boom")
        )
        for page in win._sidebar_buttons:
            self.assertEqual(self.shown_state(win, page), "failed", page)

    def test_failed_step_marks_its_own_pages(self):
        win = build_window(self.window_mod)
        detect_without_system(
            win, self.window_mod, get_available_kernels=RuntimeError("boom")
        )
        self.assertEqual(self.shown_state(win, "kernel"), "failed")
        for page in ("welcome", "installed", "wifi"):
            self.assertEqual(self.shown_state(win, page), "pages", page)
        self.assertEqual(len(action_buttons(win._home, "Try Again")), 1)
        # The retry succeeds.
        win._start_detection = MagicMock()
        action_buttons(win._home, "Try Again")[0]._emit("clicked")
        win._start_detection.assert_called_once()
        self.assertFalse(win._home._content_box.get_visible())
        detect_without_system(win, self.window_mod)
        self.assertEqual(self.shown_state(win, "kernel"), "pages")
        self.assertTrue(win._home._content_box.get_visible())
        self.assertEqual(action_buttons(win._home, "Try Again"), [])

        for probe, failed in (
            ("get_video_drivers", {"video", "installed"}),
            ("_detect_gpu_info", {"video"}),
        ):
            with self.subTest(probe):
                win = build_window(self.window_mod)
                detect_without_system(
                    win, self.window_mod, **{probe: RuntimeError("boom")}
                )
                pages = ("welcome", "installed", "kernel", "video", "wifi")
                shown = {p for p in pages if self.shown_state(win, p) == "failed"}
                self.assertEqual(shown, failed)

    def test_failed_device_scan_needs_no_driver_nowhere(self):
        win = build_window(self.window_mod)
        detect_without_system(
            win, self.window_mod, detect_all_devices=RuntimeError("boom")
        )
        for page in ("wifi", "ethernet", "bluetooth"):
            section = win._category_sections[page]
            self.assertTrue(section._empty_retry_btn.get_visible(), page)
        self.assertEqual(self.shown_state(win, "installed"), "pages")
        self.assertEqual(len(action_buttons(win._home, "Try Again")), 1)

    def test_partial_repositories_named_on_kernel_page(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        running = {"name": "linux612", "version": "6.12.1-1", "installed": True}
        section.set_preloaded_data([running], "linux612", [], ["error: extra.db"])
        refresh = MagicMock()
        section.set_refresh_handler(refresh)
        [retry] = action_buttons(section._incomplete_box, "Try Again")
        retry._emit("clicked")
        refresh.assert_called_once()
        section.set_preloaded_data([running], "linux612", [])
        self.assertFalse(section._incomplete_box.get_visible())

    def test_refresh_returns_the_focus_unless_the_person_navigated(self):
        steps = {
            "stayed": (lambda win: None, True),
            "chose Home": (
                lambda win: win._on_sidebar_button_toggled(
                    win._sidebar_buttons["welcome"], "welcome"
                ),
                False,
            ),
            "followed a link": (lambda win: win._navigate_to("welcome"), False),
            "tried again": (lambda win: win._on_retry_detection(), True),
        }
        for error in (None, RuntimeError("boom")):
            for name, (step, returned) in steps.items():
                win = build_window(self.window_mod)
                win._select_sidebar_page("kernel")
                home = win._sidebar_buttons["welcome"]
                with (
                    self.subTest(name, error=error),
                    patch.object(win, "_start_detection"),
                    patch.object(win._content_state, "child_focus") as child_focus,
                ):
                    win.refresh_data_async()
                    win.set_focus(home)
                    home.set_active(True)
                    step(win)
                    detect_without_system(
                        win, self.window_mod, compute_obsolete_kernels=error
                    )
                    self.assertEqual(child_focus.called, returned)

    def test_queued_refresh_success_shows_pages(self):
        win = build_window(self.window_mod)
        detect_without_system(
            win, self.window_mod, compute_obsolete_kernels=RuntimeError("boom")
        )
        self.assertEqual(win._content_state.get_visible_child_name(), "failed")
        # The refresh queued behind it succeeds, with no Try Again pressed.
        detect_without_system(win, self.window_mod)
        self.assertEqual(win._content_state.get_visible_child_name(), "pages")

    def test_detection_success_shows_the_pages(self):
        win = build_window(self.window_mod)
        detect_without_system(win, self.window_mod)
        self.assertEqual(win._content_state.get_visible_child_name(), "pages")
        self.assertTrue(win._home._content_box.get_visible())

    def test_category_failure_offers_retry_and_stays(self):
        category_mod = importlib.import_module("ui.category_page")
        section = category_mod.CategorySection(
            title="Wi-Fi", description="", icon_name="wifi", category_id="wifi"
        )
        # Detection is running: the page says so instead of showing nothing.
        self.assertIsNotNone(section._loading_box)
        section.show_error("Hardware detection failed.")
        self.assertIsNone(section._loading_box)
        self.assertTrue(section._empty_retry_btn.get_visible())
        section.set_show_all(True)
        self.assertEqual(section._empty_status.get_title(), "Detection Error")
        self.assertFalse(section._empty_show_all_btn.get_visible())

        refresh = MagicMock()
        section.set_refresh_handler(refresh)
        section._empty_retry_btn._emit("clicked")
        refresh.assert_called_once()
        self.assertFalse(section._empty_status.get_visible())
        self.assertIsNotNone(section._loading_box)

        section.set_items([make_item("rtl8821ce", category="wifi", detected=True)])
        self.assertIsNone(section._loading_box)
        self.assertFalse(section._empty_status.get_visible())
        self.assertEqual(shown_names(section), {"rtl8821ce"})


class TestInstallRequestDuringOperation(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_request_waits_for_open_dialogs(self):
        window_mod = importlib.import_module("ui.window")
        adw = importlib.import_module("gi.repository.Adw")
        win = build_window(window_mod)
        section = MagicMock()
        win._category_sections = {"wifi": section}
        win._categories_ready = True
        idle = []
        confirmation = adw.AlertDialog()
        with (
            patch.object(win, "_navigate_to"),
            patch.object(win, "refresh_data_async"),
            patch.object(
                window_mod.GLib, "idle_add", side_effect=lambda f, **_: idle.append(f)
            ),
        ):
            confirmation.present(win)
            win.request_install("broadcom-wl")
            # The confirmation closes, then its response starts the operation.
            confirmation.close()
            win.progress_dialog.present(win)
            for callback in idle:
                callback()
            section.prompt_install.assert_not_called()
            idle.clear()
            win.progress_dialog.close()
            for callback in idle:
                callback()
        section.prompt_install.assert_called_once()

    def test_request_waits_for_a_running_plan(self):
        # A section plans in the background before its dialog opens.
        window_mod = importlib.import_module("ui.window")
        adw = importlib.import_module("gi.repository.Adw")
        win = build_window(window_mod)
        section = MagicMock()
        win._category_sections = {"wifi": section}
        win._categories_ready = True
        win.mesa_section._planning_button = object()
        with (
            patch.object(win, "_navigate_to"),
            patch.object(win, "refresh_data_async"),
        ):
            win.request_install("broadcom-wl")
            section.prompt_install.assert_not_called()
            # The plan ends in its dialog; closing it lets the request through.
            win.mesa_section._planning_button = None
            confirmation = adw.AlertDialog()
            confirmation.present(win)
            with patch.object(
                window_mod.GLib, "idle_add", side_effect=lambda f, **_: f()
            ):
                confirmation.close()
        section.prompt_install.assert_called_once()

    def test_request_looks_for_the_device_just_plugged_in(self):
        win = build_window(importlib.import_module("ui.window"))
        win._category_sections = {"wifi": MagicMock()}
        with (
            patch.object(win, "_navigate_to"),
            patch.object(win, "refresh_data_async") as refresh,
        ):
            win.request_install("broadcom-wl")
            refresh.assert_not_called()
            win._categories_ready = True
            win.request_install("broadcom-wl")
        refresh.assert_called_once()

    def test_requests_queue_without_repeats(self):
        # A second notification while the first waits must not replace it.
        win = build_window(importlib.import_module("ui.window"))
        section = MagicMock()
        section.find_item.side_effect = lambda package: f"item-{package}"
        win._category_sections = {"wifi": section}
        for package in ("broadcom-wl", "rtl8821ce", "broadcom-wl"):
            win.request_install(package)
        section.prompt_install.assert_not_called()
        win._categories_ready = True
        with patch.object(win, "_navigate_to"):
            # Each confirmation that closes lets the next request through.
            for _closed in range(3):
                win._handle_pending_install()
        self.assertEqual(
            [call.args[0] for call in section.prompt_install.call_args_list],
            ["item-broadcom-wl", "item-rtl8821ce"],
        )


class TestInstallRequestFeedback(unittest.TestCase):
    """An --install request that offers nothing to install says why."""

    def setUp(self):
        reload_ui_modules()
        self.window_mod = importlib.import_module("ui.window")
        self.category_mod = importlib.import_module("ui.category_page")
        self.win = build_window(self.window_mod)
        self.win._categories_ready = True
        self.win._category_sections["wifi"].set_items(
            [make_item("broadcom-wl", category="wifi", installed=True)]
        )
        refresh = patch.object(self.win, "refresh_data_async")
        refresh.start()
        self.addCleanup(refresh.stop)

    def test_installed_package_is_named(self):
        with (
            patch.object(self.category_mod, "present_message") as message,
            patch.object(self.win, "_navigate_to") as navigate,
        ):
            self.win.request_install("broadcom-wl")
        navigate.assert_called_once_with("wifi")
        message.assert_called_once()
        self.assertIn("broadcom-wl", message.call_args.args[2])

    def test_unknown_package_is_named(self):
        with patch.object(self.window_mod, "present_message") as message:
            self.win.request_install("no-such-driver")
        message.assert_called_once()
        self.assertIn("no-such-driver", message.call_args.args[2])

    def test_failed_detection_offers_no_answer(self):
        # A package a failed scan did not find may well be offered.
        self.win._failed_categories = {"wifi"}
        with patch.object(self.window_mod, "present_message") as message:
            self.win.request_install("no-such-driver")
        # Compare with the translated string: the suite runs in any locale.
        failed = "Hardware detection failed. Check system logs for details."
        self.assertEqual(message.call_args.args[2], self.window_mod._(failed))

    def test_unlisted_firmware_under_other(self):
        from core.driver_database import FirmwareEntry

        db = self.window_mod._empty_database_view()
        firmware = FirmwareEntry(
            name="aic94xx-firmware",
            category="firmware",
            description="",
            package="aic94xx-firmware",
        )
        db.firmware = [firmware]
        self.win._populate_category_sections(db)
        self.assertIs(
            self.win._category_sections["other"].find_item("aic94xx-firmware"),
            firmware,
        )


class TestProgressDialogFocus(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_focus_stays_in_the_dialog(self):
        # Without a focus inside, Escape reached the window behind it.
        progress_mod = importlib.import_module("ui.progress_dialog")
        gtk = importlib.import_module("gi.repository.Gtk")
        dialog = progress_mod.ProgressDialog(gtk.Window())
        dialog.show_progress("Installing")
        self.assertIs(dialog.get_focus(), dialog._terminal_expander)
        dialog._show_result_idle(True, "done")
        self.assertIs(dialog.get_focus(), dialog._close_btn)
        # The next operation names the dialog, not the last result.
        dialog.show_progress("Removing")
        self.assertEqual(dialog._accessible[0][1], "Removing")


def action_buttons(widget, label: str) -> list:
    """Buttons showing *label* anywhere below *widget*."""
    found = []
    for child in getattr(widget, "_children", []):
        if type(child).__name__ == "Button" and child.get_label() == label:
            found.append(child)
        found.extend(action_buttons(child, label))
    return found


class TestActionButtonsNameTheirPackage(unittest.TestCase):
    """GTK names a labelled button from its label alone, so the package a row
    button acts on must reach assistive technology as its description (the
    tooltip): an accessible label set on it is never read."""

    def setUp(self):
        reload_ui_modules()

    def assert_described(self, buttons, package: str) -> None:
        self.assertTrue(buttons)
        for button in buttons:
            self.assertIn(package, button.get_tooltip_text() or "")

    def test_category_rows(self):
        category_mod = importlib.import_module("ui.category_page")
        installed = make_item("rtl8821ce", category="wifi", installed=True)
        missing = make_item("rtl8852au", category="wifi", detected=True)
        section = printer_section(category_mod, [installed, missing])
        self.assert_described(action_buttons(section, "Remove"), "rtl8821ce")
        self.assert_described(action_buttons(section, "Install"), "rtl8852au")

    def test_kernel_rows(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        section.set_preloaded_data(
            [
                {"name": "linux612", "version": "6.12.10-1", "installed": True},
                {"name": "linux66", "version": "6.6.70-1", "installed": True},
            ],
            "linux612",
            [{"name": "linux66", "version": "6.6.70-1"}],
        )
        self.assert_described(action_buttons(section, "Remove"), "linux66")

    def test_release_candidate_listed_as_testing(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        section.set_preloaded_data(
            [
                {"name": "linux612", "version": "6.12.10-1", "installed": True},
                {"name": "linux619", "version": "6.19.1-1", "installed": False},
                {"name": "linux74", "version": "7.4.0rc2-3", "installed": False},
            ],
            "linux612",
            [],
        )

        def group(title: str):
            for card in section._available_container._children:
                heading = card._children[0]._children[0]._children[-1]
                if heading.get_text() == f"<b>{title}</b>":
                    return card
            return None

        self.assert_described(
            action_buttons(group("Testing (Release Candidates)"), "Install"), "linux74"
        )
        self.assert_described(action_buttons(group("Standard"), "Install"), "linux619")
        self.assertEqual(len(action_buttons(group("Standard"), "Install")), 1)

    def test_installed_rows(self):
        installed_mod = importlib.import_module("ui.installed_page")
        page = installed_mod.InstalledPage()
        firmware = make_item("bt-firmware", category="bluetooth", installed=True)
        page.set_installed_data(
            modules=[],
            firmware=[firmware],
            printers=[],
            scanners=[],
            kernels=[],
            running_kernel="",
            video_drivers=[],
            mesa_drivers=[],
        )
        self.assert_described(action_buttons(page, "Remove"), "bt-firmware")


def build_mesa(mesa_mod):
    with patch.object(
        mesa_mod.MesaSection, "_detect_virtual_machine", return_value=False
    ):
        return mesa_mod.MesaSection()


class TestVideoSectionStatus(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_show_all_leaves_section_status(self):
        # NVIDIA proprietary: Show all lists vulkan-nouveau, which this
        # computer does not use, so its absence is no missing package.
        mesa_mod = importlib.import_module("ui.mesa_page")
        from ui.mesa_data import _PURPOSE_SECTIONS, _init_purpose_sections

        _init_purpose_sections()
        gaming = next(s for s in _PURPOSE_SECTIONS if s["id"] == "gaming")
        mesa = build_mesa(mesa_mod)
        mesa._gpu_vendors = {"nvidia"}
        mesa._has_nvidia_proprietary = True
        mesa._active_mesa = "stable"
        mesa.pkg_manager = MagicMock()
        mesa.pkg_manager.is_package_installed.side_effect = lambda name: (
            name != "vulkan-nouveau"
        )
        mesa._show_all = True
        with patch.object(mesa_mod.Gtk.Image, "new_from_icon_name") as icon:
            mesa._build_purpose_section(gaming)
        names = [call.args[0] for call in icon.call_args_list]
        self.assertIn("emblem-ok-symbolic", names)
        self.assertNotIn("dialog-warning-symbolic", names)


class TestMainLoopWork(unittest.TestCase):
    """Clicks and toggles leave pacman and per-row popovers off the main loop."""

    def setUp(self):
        reload_ui_modules()

    def test_kernel_plan_runs_in_a_worker(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        gtk = importlib.import_module("gi.repository.Gtk")
        section = kernel_mod.KernelSection()
        section.kernel_manager = MagicMock()
        section.kernel_manager.plan_kernel_install.side_effect = OSError("no db")
        button = gtk.Button(label="Install")
        with (
            patch("threading.Thread") as thread,
            patch.object(kernel_mod, "present_message") as message,
        ):
            section._on_install_clicked(button, {"name": "linux619"})
            section.kernel_manager.plan_kernel_install.assert_not_called()
            self.assertFalse(button._sensitive)
            thread.call_args.kwargs["target"]()
        message.assert_called_once()
        self.assertIn("no db", message.call_args.args[2])
        self.assertTrue(button._sensitive)
        self.assertEqual(button.get_label(), "Install")

    def test_plan_returns_only_a_lost_focus(self):
        # The wait makes the button insensitive, which takes its focus away.
        gtk = importlib.import_module("gi.repository.Gtk")
        win = build_window(importlib.import_module("ui.window"))
        home, wifi = (win._sidebar_buttons[page] for page in ("welcome", "wifi"))
        for case, focus, mapped, returned in (
            ("stayed", home, True, True),
            ("nothing focused", None, True, True),
            ("page's scrolled area", gtk.ScrolledWindow(), True, True),
            ("focus moved on the page", wifi, True, False),
            ("went to another page", wifi, False, False),
            ("went home", home, False, False),
        ):
            button = gtk.Button(label="Remove")
            on_plan = MagicMock()
            with (
                self.subTest(case),
                patch("threading.Thread") as thread,
                patch.object(win.kernel_section, "_get_window", return_value=win),
                patch.object(button, "has_focus", return_value=True),
                patch.object(button, "get_mapped", return_value=mapped, create=True),
                patch.object(button, "grab_focus") as grab,
            ):
                win.kernel_section._plan_in_background(
                    button, list, on_plan, MagicMock()
                )
                win.set_focus(focus)
                thread.call_args.kwargs["target"]()
                on_plan.assert_called_once()
                self.assertEqual(grab.called, returned)

    def test_plan_without_thread_frees_button(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        gtk = importlib.import_module("gi.repository.Gtk")
        section = kernel_mod.KernelSection()
        section.kernel_manager = MagicMock()
        button = gtk.Button(label="Install")
        with (
            patch("threading.Thread") as thread,
            patch.object(kernel_mod, "present_message") as message,
        ):
            thread.return_value.start.side_effect = RuntimeError("no thread")
            section._on_install_clicked(button, {"name": "linux619"})
        message.assert_called_once()
        self.assertTrue(button._sensitive)
        self.assertFalse(section.planning())

    def test_kernel_removal_plan_in_worker(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        gtk = importlib.import_module("gi.repository.Gtk")
        section = kernel_mod.KernelSection()
        section.kernel_manager = MagicMock()
        section.kernel_manager.get_modules_for_remove.return_value = ["linux66-headers"]
        section.kernel_manager.running_kernel_in.return_value = None
        section._all_kernels = [{"name": "linux66", "installed": True}]
        button = gtk.Button(label="Remove")
        with (
            patch("threading.Thread") as thread,
            patch.object(kernel_mod.Adw, "AlertDialog") as dialog,
        ):
            section._on_remove_clicked(button, {"name": "linux66"})
            section.kernel_manager.get_modules_for_remove.assert_not_called()
            section.kernel_manager.running_kernel_in.assert_not_called()
            self.assertFalse(button._sensitive)
            thread.call_args.kwargs["target"]()
        dialog.return_value.present.assert_called_once()
        response = dialog.return_value.connect.call_args.args
        self.assertEqual(response[-1], ["linux66", "linux66-headers"])
        self.assertTrue(button._sensitive)

    def ask_removal(self, kernels, obsolete, remove) -> tuple[str, list, MagicMock]:
        """Click *remove* on a page of *kernels*: the dialog's body, its
        response's arguments and the kernel manager."""
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        section.kernel_manager = manager = MagicMock()
        manager.get_modules_for_remove.side_effect = lambda name: [
            f"{name}-headers",
            "shared-module",
        ]
        manager.running_kernel_in.return_value = None
        section.set_preloaded_data(kernels, "linux612", obsolete)
        with (
            patch("threading.Thread") as thread,
            patch.object(kernel_mod.Adw, "AlertDialog") as alert,
        ):
            remove(section)
            thread.call_args.kwargs["target"]()
        dialog = alert.return_value
        dialog.present.assert_called_once()
        section._on_remove_response(dialog, "remove", *dialog.connect.call_args[0][2:])
        return dialog.set_body.call_args.args[0], manager

    def test_removal_names_packages_and_last_backup(self):
        running = {"name": "linux612", "version": "6.12.1-1", "installed": True}
        other = {"name": "linux618", "version": "6.18.1-1", "installed": True}
        old = [
            {"name": name, "version": "1", "installed": True, "obsolete": True}
            for name in ("linux61", "linux66")
        ]

        def remove_all(section):
            section._bulk_remove_btn._emit("clicked")

        def remove_other(section):
            action_buttons(section._installed_list, "Remove")[0]._emit("clicked")

        cases = (
            ("backup stays", [running, other], old, remove_all, False),
            ("no backup left", [running], old, remove_all, True),
            ("obsolete stays", [running, other], old, remove_other, False),
            ("last one", [running, other], [], remove_other, True),
        )
        for name, kernels, obsolete, remove, warned in cases:
            with self.subTest(name):
                body, manager = self.ask_removal(kernels, obsolete, remove)
                self.assertEqual(body.startswith("⚠"), warned)
                [removed] = manager.remove_kernels.call_args.args
                expected = [
                    f"{k['name']}{s}" for k in removed for s in ("", "-headers")
                ]
                packages = manager.remove_kernels.call_args.kwargs["packages"]
                self.assertCountEqual(packages, [*expected, "shared-module"])

    def test_refused_removal_tells_certain_from_possible(self):
        # Running the updated linux612 until the restart: its name is a guess.
        from core.kernel_manager import RunningKernel

        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        section.set_preloaded_data([], "linux612", [])
        said = {}
        for certain in (True, False):
            running = RunningKernel("linux612", certain)
            with patch.object(kernel_mod, "present_message") as message:
                section._confirm_removal(
                    [{"name": "linux612"}], (["linux612"], running)
                )
            said[certain] = message.call_args.args[1:]
        self.assertNotEqual(said[True][0], said[False][0])
        self.assertIn("linux612", said[False][0])
        self.assertEqual(said[False][1], RunningKernel("linux612", False).refusal)

    def test_install_dialog_shows_the_warning(self):
        from core.kernel_manager import KernelInstallPlan

        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        for warning in ("no linux618-nvidia", ""):
            plan = KernelInstallPlan("linux618", ["linux618"], warning=warning)
            with patch.object(kernel_mod.Adw, "AlertDialog") as alert:
                section._confirm_kernel_install({"name": "linux618"}, plan)
            body = alert.return_value.set_body.call_args.args[0]
            self.assertEqual(body.startswith("⚠"), bool(warning))
            self.assertIn(warning, body)
            alert.return_value.present.assert_called_once()

    def test_last_backup_label_counts_obsolete_kernels(self):
        kernel_mod = importlib.import_module("ui.kernel_page")
        section = kernel_mod.KernelSection()
        kernels = [
            {"name": name, "version": "1", "installed": True}
            for name in ("linux612", "linux618")
        ]
        for obsolete, labeled in ([], 1), ([{"name": "linux61", "version": "1"}], 0):
            section.set_preloaded_data(kernels, "linux612", obsolete)
            rows = section._installed_list._children
            [row] = rows
            labels = [getattr(child, "_text", None) for child in row._children]
            self.assertEqual(labels.count(kernel_mod._("Last backup")), labeled)

    def test_plan_dialog_waits_for_open_dialog(self):
        # Another operation's progress dialog is open when the plan ends.
        kernel_mod = importlib.import_module("ui.kernel_page")
        gtk = importlib.import_module("gi.repository.Gtk")
        adw = importlib.import_module("gi.repository.Adw")
        section = kernel_mod.KernelSection()
        section.kernel_manager = MagicMock()
        section.kernel_manager.get_modules_for_remove.return_value = []
        section.kernel_manager.running_kernel_in.return_value = None
        section._all_kernels = [{"name": "linux66", "installed": True}]
        window = adw.ApplicationWindow()
        section._parent = window
        progress = adw.Dialog()
        progress.present(window)
        button = gtk.Button(label="Remove")
        with (
            patch("threading.Thread") as thread,
            patch.object(kernel_mod.Adw, "AlertDialog") as dialog,
        ):
            section._on_remove_clicked(button, {"name": "linux66"})
            thread.call_args.kwargs["target"]()
            dialog.return_value.present.assert_not_called()
            self.assertTrue(section.planning())
            progress.close()
        dialog.return_value.present.assert_called_once()
        self.assertFalse(section.planning())

    def test_video_show_all_runs_no_pacman(self):
        from core import package_manager

        mesa = build_mesa(importlib.import_module("ui.mesa_page"))
        packages = package_manager.PackageManager()
        listing = MagicMock(returncode=0, stdout="mesa 25.2-1\nvulkan-radeon 25.2-1\n")
        with patch.object(package_manager.subprocess, "run", return_value=listing):
            packages.get_installed_packages()
        mesa.pkg_manager = packages
        gpu = {"nvidia_loaded": False, "nvidia_pkg": False, "gpus": []}
        gpu["gpus"].append({"name": "AMD Radeon 780M", "nvidia": False})
        mesa.set_preloaded_data([], gpu, [])
        sections = len(mesa._vendor_container._children)
        with patch.object(package_manager.subprocess, "run") as run:
            mesa.set_show_all(True)
        run.assert_not_called()
        # Show all lists the packages for other GPUs too, NVIDIA or not.
        self.assertGreater(len(mesa._vendor_container._children), sections)

    def test_row_popover_built_on_hover(self):
        tooltip_mod = importlib.import_module("utils.tooltip_helper")
        category_mod = importlib.import_module("ui.category_page")
        items = [
            make_item(f"epson-model-{idx}", category="printer") for idx in range(30)
        ]
        with patch.object(tooltip_mod.Gtk, "Popover") as popover:
            section = printer_section(category_mod, items)
            popover.assert_not_called()
            row = section._row_data[0][0]
            motion = row._controllers[-1]
            motion._widget = row
            motion._emit("enter", 1.0, 1.0)
        popover.assert_called_once()


class TestMesaSwitchPlanning(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()
        self.mesa_mod = importlib.import_module("ui.mesa_page")
        gtk = importlib.import_module("gi.repository.Gtk")
        self.button = gtk.Button(label="Switch")
        self.driver = {"id": "big", "name": "mesa-big", "active": False}

    def test_second_click_waits_for_the_plan(self):
        # Planning takes seconds; a second click must not stack a second
        # confirmation dialog, and the button shows the wait.
        mesa = build_mesa(self.mesa_mod)
        with patch("threading.Thread") as thread:
            mesa._on_mesa_switch_clicked(self.button, self.driver)
            mesa._on_mesa_switch_clicked(self.button, self.driver)
        self.assertEqual(thread.call_count, 1)
        self.assertFalse(self.button._sensitive)

    def test_failed_plan_is_reported(self):
        mesa = build_mesa(self.mesa_mod)
        mesa.mesa_manager = MagicMock()
        mesa.mesa_manager.plan_switch.side_effect = OSError("pacman not found")
        with (
            patch("threading.Thread") as thread,
            patch.object(self.mesa_mod, "present_message") as message,
        ):
            mesa._on_mesa_switch_clicked(self.button, self.driver)
            thread.call_args.kwargs["target"]()
        message.assert_called_once()
        self.assertIn("pacman not found", message.call_args.args[2])
        self.assertTrue(self.button._sensitive)
        self.assertEqual(self.button.get_label(), "Switch")

    def test_switch_installs_only_the_variant(self):
        from core.mesa_manager import MesaSwitchPlan

        mesa = build_mesa(self.mesa_mod)
        mesa.mesa_manager = MagicMock()
        mesa.progress_dialog = ProgressSpy()
        plan = MesaSwitchPlan("big", "mesa-big", install=["mesa-big", "lib32-mesa-big"])
        mesa._on_mesa_confirm_response(None, "apply", "Big", plan)
        pamac = mesa.mesa_manager.run_pamac_installer
        pamac.assert_called_once()
        self.assertEqual(pamac.call_args.args, (["mesa-big", "lib32-mesa-big"],))
        self.assertNotIn("remove", pamac.call_args.kwargs)

    def test_nvidia_switch_names_both_drivers(self):
        from core.gpu_drivers import VideoDriver

        mesa = build_mesa(self.mesa_mod)
        installed = VideoDriver(name="video-nvidia", branch="current", installed=True)
        wanted = VideoDriver(name="video-nvidia-580xx", branch="580xx")
        mesa._nvidia_installed = installed
        with patch.object(self.mesa_mod.Adw, "AlertDialog") as dialog:
            mesa._on_video_driver_switch_clicked(None, wanted)
        body = dialog.return_value.set_body.call_args.args[0]
        self.assertIn(installed.display_name, body)
        self.assertIn(wanted.display_name, body)
        self.assertNotIn("video nvidia", body)

    def test_nvidia_compiled_here_warns_under_secure_boot(self):
        from core.gpu_drivers import VideoDriver

        mesa = build_mesa(self.mesa_mod)
        mesa._repo_set = {"linux-big-nvidia"}
        mesa._nvidia_installed = None
        driver = VideoDriver(name="video-nvidia", branch="current", module="nvidia")
        for secure_boot, kernel, warned in (
            (True, "linux-xanmod", True),
            (True, "linux-big", False),
            (False, "linux-xanmod", False),
        ):
            for confirm in (
                mesa._on_video_driver_install_clicked,
                mesa._on_video_driver_switch_clicked,
            ):
                with (
                    self.subTest(kernel=kernel, confirm=confirm.__name__),
                    patch.object(
                        self.mesa_mod, "secure_boot_enabled", return_value=secure_boot
                    ),
                    patch.object(
                        self.mesa_mod, "installed_kernels", return_value=[kernel]
                    ),
                    patch.object(self.mesa_mod.Adw, "AlertDialog") as dialog,
                ):
                    confirm(None, driver)
                    body = dialog.return_value.set_body.call_args.args[0]
                    self.assertEqual("Secure Boot" in body, warned)

    def test_switch_counts_only_with_the_variant_in_use(self):
        from core.mesa_manager import MesaSwitchPlan

        mesa = build_mesa(self.mesa_mod)
        mesa.mesa_manager = MagicMock()
        mesa.mesa_manager.last_error_hint = None
        mesa.progress_dialog = ProgressSpy()
        plan = MesaSwitchPlan("big", "mesa-big", install=["mesa-big"])
        mesa._on_mesa_confirm_response(None, "apply", "Big", plan)
        done = mesa.mesa_manager.run_pamac_installer.call_args.kwargs[
            "complete_callback"
        ]
        for active, expected in (("big", True), ("stable", False)):
            mesa.mesa_manager.active_driver.return_value = active
            mesa.progress_dialog.success.clear()
            mesa.progress_dialog.errors.clear()
            done(True)
            self.assertEqual(bool(mesa.progress_dialog.success), expected, active)
            self.assertEqual(bool(mesa.progress_dialog.errors), not expected, active)
        # The report names the variant as the confirmation did.
        self.assertIn("Big", mesa.progress_dialog.output[-1])
        self.assertNotIn("mesa-big", mesa.progress_dialog.output[-1])


class TestNvidiaBranchRows(unittest.TestCase):
    """An NVIDIA branch that does not drive the GPU says so, whatever is
    installed; a compatible one replaces the installed driver."""

    def setUp(self):
        reload_ui_modules()

    def rows(self, installed: str | None) -> dict:
        from core.gpu_drivers import VideoDriver

        mesa = build_mesa(importlib.import_module("ui.mesa_page"))
        mesa.pkg_manager = MagicMock()
        mesa._show_all = True
        drivers = [
            VideoDriver(
                name=name,
                compatible=name != "video-nvidia-470xx",
                recommended=name == "video-nvidia",
                installed=name == installed,
                branch=branch,
            )
            for name, branch in (
                ("video-nvidia", "current"),
                ("video-nvidia-580xx", "580xx"),
                ("video-nvidia-470xx", "470xx"),
            )
        ]
        mesa._build_vendor_sections(drivers)
        buttons = {}
        for row, driver in mesa._video_driver_rows:
            for label in ("Install", "Switch", "Remove"):
                for button in action_buttons(row, label):
                    buttons[driver.name] = button
        return buttons

    def test_driver_offered_only_to_a_supported_card(self):
        from core.gpu_drivers import VideoDriver

        mesa_mod = importlib.import_module("ui.mesa_page")
        unsupported = mesa_mod._("No NVIDIA driver supports this video card.")

        def texts(widget):
            found = [getattr(widget, "_text", "")]
            for child in getattr(widget, "_children", []):
                found.extend(texts(child))
            return found

        # Neither name's number tells: the A2000 is supported, the 9800 GT not.
        cards = (
            ("NVIDIA Corporation GA106 [RTX A2000]", True),
            ("NVIDIA Corporation G92 [GeForce 9800 GT]", False),
        )
        for name, compatible in cards:
            with self.subTest(name):
                mesa = build_mesa(mesa_mod)
                mesa.pkg_manager = MagicMock()
                gpu = {"nvidia_loaded": False, "nvidia_pkg": False}
                gpu["gpus"] = [{"name": name, "nvidia": True}]
                driver = VideoDriver(
                    name="video-nvidia", branch="current", compatible=compatible
                )
                mesa.set_preloaded_data([], gpu, [driver])
                self.assertEqual(mesa._nvidia_desc_label.get_visible(), compatible)
                shown = texts(mesa._vendor_container)
                self.assertEqual(unsupported not in shown, compatible)

    def test_incompatible_branch_gives_its_reason(self):
        for installed in ("video-nvidia", None):
            with self.subTest(installed=installed):
                buttons = self.rows(installed)
                legacy = buttons["video-nvidia-470xx"]
                self.assertEqual(legacy.get_label(), "Install")
                self.assertFalse(legacy.get_sensitive())
                self.assertEqual(
                    legacy.get_tooltip_text(), "Not compatible with your graphics card"
                )
        self.assertEqual(
            self.rows("video-nvidia")["video-nvidia-580xx"].get_label(), "Switch"
        )
        self.assertEqual(self.rows(None)["video-nvidia-580xx"].get_label(), "Install")


class TestNvidiaProprietaryDetection(unittest.TestCase):
    def setUp(self):
        reload_ui_modules()

    def test_legacy_branch_counts_as_proprietary(self):
        # Oracle: pacman -Si nvidia-580xx-utils provides nvidia-utils=580.x,
        # so pacman resolves the dependency; its name and description never
        # contain "nvidia-utils".
        mesa_mod = importlib.import_module("ui.mesa_page")

        def fake_pacman(argv, **_kwargs):
            out, code = "", 0
            if argv[:2] == ["pacman", "-Qs"]:
                out = "local/nvidia-580xx-utils 580.126.18-1\n    NVIDIA 580 drivers utilities\n"
            elif argv[:2] == ["pacman", "-T"]:
                code = 0 if argv[2:] == ["nvidia-utils"] else 127
            return SimpleNamespace(returncode=code, stdout=out, stderr="")

        with patch.object(mesa_mod.subprocess, "run", side_effect=fake_pacman):
            info = mesa_mod.MesaSection._detect_gpu_info()
        self.assertTrue(info["nvidia_pkg"])
