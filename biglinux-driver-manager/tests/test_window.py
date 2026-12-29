"""The main window: how it shows a detection, keeps the focus and answers a
request to install a driver."""

import unittest
from unittest.mock import MagicMock, patch

from core.driver_database import DriverDatabase, FirmwareEntry, PeripheralEntry
from core.network_printers import NetworkPrinter
from gi.repository import Adw, Gdk, Gtk
from page_fakes import (
    action_buttons,
    build_window,
    make_detection,
    make_item,
    make_kernel,
)
from ui import window


def show(win, found=None, **facts):
    """Give *win* a detection's result; the network has no printers."""
    if found is None:
        found = make_detection(**facts)
    with patch.object(window.threading, "Thread"):
        if isinstance(found, Exception):
            with (
                patch.object(window, "detect", side_effect=found),
                patch.object(win._logger, "exception"),
            ):
                win._detect()
        else:
            with patch.object(window, "detect", return_value=found):
                win._detect()


def shown_state(win, page: str) -> str:
    win._select_sidebar_page(page)
    return win._content_state.get_visible_child_name()


class TestLayout(unittest.TestCase):
    def test_every_width_that_is_narrow_collapses_the_sidebar(self):
        # Adwaita applies only the last breakpoint that matches.
        win = build_window()
        self.assertEqual(len(win.breakpoints), 2)
        for breakpoint in win.breakpoints:
            self.assertIn((win._split_view, "collapsed", True), breakpoint.setters)

    def test_escape_goes_home(self):
        win = build_window()
        win._select_sidebar_page("kernel")
        self.assertTrue(win._on_key_pressed(None, Gdk.KEY_Escape, None, None))
        self.assertEqual(win._stack.get_visible_child_name(), "welcome")

    def test_show_all_reaches_every_driver_page(self):
        win = build_window()
        show(win)
        win._show_all_switch.set_active(True)
        self.assertTrue(win.mesa_section._show_all)
        self.assertTrue(all(s._show_all for s in win._category_sections.values()))
        self.assertIn("incompatible", win._show_all_label.get_label())

    def test_the_restart_notice_can_be_dismissed(self):
        win = build_window()
        win.show_reboot_banner()
        self.assertTrue(win._reboot_banner.get_revealed())
        win._reboot_banner._emit("button-clicked")
        self.assertFalse(win._reboot_banner.get_revealed())

    def test_every_page_that_changes_packages_refreshes_them_all(self):
        win = build_window()
        pages = (
            win.kernel_section,
            win.mesa_section,
            win._installed_page,
            *win._category_sections.values(),
        )
        self.assertEqual(win._home._on_refresh, win.refresh_data_async)
        for page in pages:
            self.assertEqual(page._refresh_handler, win.refresh_data_async)

    def test_about_opens(self):
        win = build_window()
        win._on_about_activated(None, None)
        self.assertIsInstance(win.get_visible_dialog(), Adw.AboutDialog)


class TestDetectionShown(unittest.TestCase):
    def test_each_entry_goes_to_the_page_of_its_category(self):
        win = build_window()
        database = DriverDatabase(
            modules=[make_item("rtl8xxxu")],
            firmware=[make_item("bt-firmware", FirmwareEntry, category="bluetooth")],
            printers=[make_item("brlaser", PeripheralEntry)],
            scanners=[make_item("sane-airscan", PeripheralEntry, category="scanner")],
        )
        show(win, database=database)
        self.assertEqual(
            {
                page: [item.name for item in section._items]
                for page, section in win._category_sections.items()
                if section._items
            },
            {
                "wifi": ["rtl8xxxu"],
                "bluetooth": ["bt-firmware"],
                "printer": ["brlaser"],
                "scanner": ["sane-airscan"],
            },
        )
        self.assertTrue(win._home._content_box.get_visible())
        self.assertTrue(win.kernel_section._running_box.get_visible())

    def test_home_tells_what_deserves_attention(self):
        win = build_window()
        show(
            win,
            database=DriverDatabase(modules=[make_item("rtl8821cu", detected=True)]),
            kernels=[make_kernel("linux612"), make_kernel("linux61", obsolete=True)],
            sync_age_days=30.4,
            offered={"vulkan-radeon": None},
        )
        alerts = [alert["message"] for alert in win._home._alerts]
        self.assertEqual(len(alerts), 3)
        self.assertIn("rtl8821cu", alerts[0])
        self.assertIn("linux61", alerts[1])
        self.assertIn("30 days ago", alerts[2])
        self.assertEqual(
            [package["name"] for package in win._home._video_missing_pkgs],
            ["vulkan-radeon"],
        )
        # A refresh starts the alerts over.
        show(win)
        self.assertEqual(win._home._alerts, [])

    def test_printers_on_the_network_are_added_later(self):
        win = build_window()
        brother = make_item("brother-hl1210w", PeripheralEntry)
        found = make_detection(database=DriverDatabase(printers=[brother]))
        show(win, found)
        section = win._category_sections["printer"]
        self.assertTrue(section._net_scan_box.get_visible())
        answer = [NetworkPrinter("Brother", "HL-1210W", "10.0.0.5")]
        with patch.object(window, "detect_network_printers", return_value=answer):
            win._find_network_printers(found)
            self.assertTrue(brother.detected)
            self.assertFalse(section._net_scan_box.get_visible())
            # The answer to a search a refresh replaced.
            show(win)
            section.set_items = MagicMock()
            brother.detected = False
            win._find_network_printers(found)
            section.set_items.assert_not_called()


class TestDetectionFailure(unittest.TestCase):
    """What could not be detected is an error with a retry, never an empty page."""

    def test_no_result_fails_every_page(self):
        for error in (
            RuntimeError("no packages"),
            # Shown only in part: a page could not draw it.
            make_detection(kernels=[{"installed": True}]),
        ):
            win = build_window()
            with patch.object(win._logger, "exception"):
                show(win, error)
            for page in win._sidebar_buttons:
                self.assertEqual(shown_state(win, page), "failed", page)

    def test_a_failed_step_fails_its_pages(self):
        win = build_window()
        show(win, kernels=[], running_kernel="", failed_pages={"kernel", "installed"})
        for page, state in (
            ("kernel", "failed"),
            ("installed", "failed"),
            ("welcome", "pages"),
            ("video", "pages"),
            ("wifi", "pages"),
        ):
            self.assertEqual(shown_state(win, page), state, page)
        [retry] = action_buttons(win._home, "Try Again")
        win._start_detection = MagicMock()
        retry._emit("clicked")
        win._start_detection.assert_called_once()
        self.assertFalse(win._home._content_box.get_visible())
        show(win)
        self.assertEqual(shown_state(win, "kernel"), "pages")
        self.assertTrue(win._home._content_box.get_visible())
        self.assertEqual(action_buttons(win._home, "Try Again"), [])

    def test_a_refresh_asked_for_meanwhile_runs_after(self):
        win = build_window()
        with patch.object(window.threading, "Thread") as thread:
            win._start_detection()
            win._start_detection()
            thread.assert_called_once()
            win._show_detection_failed()
            self.assertEqual(thread.call_count, 2)
        self.assertEqual(win._content_state.get_visible_child_name(), "failed")
        show(win)
        self.assertEqual(win._content_state.get_visible_child_name(), "pages")


class TestFocus(unittest.TestCase):
    def test_a_refresh_returns_it_unless_the_person_moved(self):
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
        for found in (make_detection(), RuntimeError("boom")):
            for name, (step, returned) in steps.items():
                win = build_window()
                win._select_sidebar_page("kernel")
                home = win._sidebar_buttons["welcome"]
                with (
                    self.subTest(name, found=type(found).__name__),
                    patch.object(win, "_start_detection"),
                    patch.object(win._content_state, "child_focus") as child_focus,
                ):
                    win.refresh_data_async()
                    win.set_focus(home)
                    home.set_active(True)
                    step(win)
                    show(win, found)
                    self.assertEqual(child_focus.called, returned)

    def test_a_plan_returns_only_a_lost_focus(self):
        # The wait makes the button insensitive, which takes its focus away.
        win = build_window()
        home, wifi = (win._sidebar_buttons[page] for page in ("welcome", "wifi"))
        for case, focus, mapped, returned in (
            ("stayed", home, True, True),
            ("nothing focused", None, True, True),
            ("page's scrolled area", Gtk.ScrolledWindow(), True, True),
            ("focus moved on the page", wifi, True, False),
            ("went to another page", wifi, False, False),
            ("went home", home, False, False),
        ):
            button = Gtk.Button(label="Remove")
            on_plan = MagicMock()
            with (
                self.subTest(case),
                patch("ui.base_page.threading.Thread") as thread,
                patch.object(win.kernel_section, "get_root", return_value=win),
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


class TestInstallRequest(unittest.TestCase):
    """``--install PACKAGE``, sent by a notification."""

    def setUp(self):
        self.win = build_window()
        self.section = MagicMock()
        self.section.find_item.side_effect = lambda package: (
            None if package == "no-such-driver" else f"item-{package}"
        )
        self.win._category_sections = {"wifi": self.section}
        for name in ("_navigate_to", "refresh_data_async"):
            stub = patch.object(self.win, name)
            setattr(self, name, stub.start())
            self.addCleanup(stub.stop)

    def asked(self) -> list[str]:
        return [call.args[0] for call in self.section.prompt_install.call_args_list]

    def test_waits_for_the_first_detection_in_order(self):
        for package in ("broadcom-wl", "rtl8821ce", "broadcom-wl"):
            self.win.request_install(package)
        self.assertEqual(self.asked(), [])
        self.refresh_data_async.assert_not_called()
        self.win._found = make_detection()
        for _closed in range(3):
            self.win._handle_pending_install()
        self.assertEqual(self.asked(), ["item-broadcom-wl", "item-rtl8821ce"])
        self._navigate_to.assert_called_with("wifi")

    def test_looks_again_for_a_device_just_plugged_in(self):
        self.win._found = make_detection()
        self.win.request_install("broadcom-wl")
        self.refresh_data_async.assert_called_once()

    def test_waits_for_the_dialogs_open(self):
        self.win._found = make_detection()
        idle = []
        confirmation = Adw.Dialog()
        with patch.object(
            window.GLib, "idle_add", side_effect=lambda f, **_: idle.append(f)
        ):
            confirmation.present(self.win)
            self.win.request_install("broadcom-wl")
            # The confirmation closes, then its response starts the operation.
            confirmation.close()
            self.win.progress_dialog.present(self.win)
            for callback in idle:
                callback()
            self.assertEqual(self.asked(), [])
            idle.clear()
            self.win.progress_dialog.close()
            for callback in idle:
                callback()
        self.assertEqual(self.asked(), ["item-broadcom-wl"])

    def test_waits_for_a_plan_and_its_dialog(self):
        self.win._found = make_detection()
        self.win.mesa_section._planning_button = Gtk.Button()
        self.win.request_install("broadcom-wl")
        self.assertEqual(self.asked(), [])
        self.win.mesa_section._planning_button = None
        confirmation = Adw.Dialog()
        confirmation.present(self.win)
        confirmation.close()
        self.assertEqual(self.asked(), ["item-broadcom-wl"])

    def test_a_package_not_found_is_named(self):
        self.win._found = make_detection()
        for failed_pages, said in (
            (set(), "no-such-driver is not among the drivers"),
            # It may well be offered: detection did not end.
            ({"wifi"}, "Hardware detection failed"),
        ):
            self.win._failed_pages = failed_pages
            with (
                patch.object(window, "present_message") as message,
                patch.object(self.win._logger, "warning"),
            ):
                self.win.request_install("no-such-driver")
            self.assertIn(said, message.call_args.args[2])

    def test_opens_the_page_asked_for(self):
        self.win.open_page("video")
        self._navigate_to.assert_called_once_with("video")
        with self.assertLogs(level="WARNING"):
            self.win.open_page("no-such-page")
        self._navigate_to.assert_called_once()
