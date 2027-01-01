"""The main window: how it shows a detection, keeps the focus and answers a
request to install a driver."""

import threading
from unittest.mock import patch

from core.driver_database import FirmwareEntry, PeripheralEntry
from core.network_printers import NetworkPrinter
from gi.repository import Gdk, Gtk
from screen import (
    WindowTest,
    buttons,
    make_database,
    make_detection,
    make_item,
    make_kernel,
    press,
    press_key,
    settle,
    shown,
    texts,
    until,
)
from ui import window


class TestLayout(WindowTest):
    def test_sidebar_collapses_in_narrow_window(self):
        for width, collapsed in ((1280, False), (680, True), (540, True)):
            with self.subTest(width):
                win = self.open(width=width)
                self.assertEqual(win._split_view.get_collapsed(), collapsed)

    def test_escape_goes_home(self):
        self.open("kernel")
        self.assertTrue(press_key(self.win, Gdk.KEY_Escape))
        self.assert_shown("What is the kernel?")

    def test_show_all_reaches_every_driver_page(self):
        for page in ("video", "wifi", "printer"):
            self.open(
                page,
                database=make_database(
                    make_item("rtl8821cu"), make_item("brlaser", PeripheralEntry)
                ),
            )
            before = len(buttons(self.page(), "Install"))
            self.win.activate_action("win.show-all")
            settle()
            with self.subTest(page):
                self.assertGreater(len(buttons(self.page(), "Install")), before)
                self.assertIn("including incompatible", " ".join(texts(self.win)))

    def test_the_restart_notice_can_be_dismissed(self):
        self.open()
        self.win.activate_action("win.recommend-restart")
        settle()
        [dismiss] = buttons(self.win, "Dismiss")
        press(dismiss)
        self.assertFalse(self.restart_recommended())


class TestDetectionShown(WindowTest):
    def test_entries_reach_their_category_page(self):
        entries = {
            "wifi": make_item("rtl8xxxu", installed=True),
            "bluetooth": make_item(
                "bt-firmware", FirmwareEntry, category="bluetooth", installed=True
            ),
            "printer": make_item("brlaser", PeripheralEntry, installed=True),
            "scanner": make_item(
                "sane-airscan", PeripheralEntry, category="scanner", installed=True
            ),
        }
        self.open(database=make_database(*entries.values()))
        for page in window._DRIVER_PAGES - {"video"}:
            self.go(page)
            removable = [
                button.get_tooltip_text() for button in buttons(self.page(), "Remove")
            ]
            with self.subTest(page):
                self.assertEqual(
                    removable,
                    [f"Remove {entries[page].package}"] if page in entries else [],
                )

    def test_network_printers_are_added_later(self):
        brother = make_item("brother-hl1210w", PeripheralEntry)
        searching = threading.Event()
        self.addCleanup(searching.set)

        def search() -> list[NetworkPrinter]:
            searching.wait()
            return [NetworkPrinter("Brother", "HL-1210W", "10.0.0.5")]

        with patch.object(window, "detect_network_printers", search):
            self.open("printer", database=make_database(brother))
            self.assert_shown("Searching for printers on the network")
            self.assertEqual(buttons(self.page(), "Install"), [])
            searching.set()
            until(lambda: buttons(self.page(), "Install"))
        self.assert_not_shown("Searching for printers on the network")

    def test_replaced_search_is_dropped(self):
        self.open("printer")
        with patch.object(window, "match_network_printers") as matched:
            self.win._show_network_printers(make_detection(), [])
        matched.assert_not_called()


class TestDetectionFailure(WindowTest):
    """What could not be detected is an error with a retry, never an empty page."""

    PAGES = ("home", "installed", "kernel", "video", "wifi", "printer")

    def failed(self, page: str) -> bool:
        self.go(page)
        return "Detection Error" in texts(self.page())

    def test_no_result_fails_every_page(self):
        for found in (
            RuntimeError("no packages"),
            # Shown only in part: a page could not draw it.
            make_detection(kernels=[{"installed": True}]),
        ):
            self.found = found
            with self.assertLogs(level="ERROR"):
                self.build()
                self.detected()
            for page in self.PAGES:
                with self.subTest(page, found=type(found).__name__):
                    self.assertTrue(self.failed(page))

    def test_a_failed_step_fails_its_pages(self):
        self.open(kernels=[], running_kernel="", failed_pages={"kernel", "installed"})
        self.assertEqual(
            [page for page in self.PAGES if self.failed(page)], ["installed", "kernel"]
        )
        self.go("home")
        self.assert_shown("Hardware detection failed")
        self.found = make_detection()
        press(self.button("Try Again"))
        self.detected(2)
        self.assertEqual([page for page in self.PAGES if self.failed(page)], [])

    def test_refresh_during_detection_runs_after(self):
        self.open()
        running = threading.Event()
        self.addCleanup(running.set)
        detected = self._detect

        def detect():
            running.wait()
            return detected()

        with patch.object(window, "detect", detect):
            for _asked in range(3):
                self.win.refresh()
                settle()
            running.set()
            self.detected(3)
        self.assertEqual(self.detections, 3)


class TestFocus(WindowTest):
    OFFERED = make_kernel("linux619", "6.19.1-1", installed=False)

    def test_refresh_keeps_focus_on_page(self):
        for found in (None, RuntimeError("boom")):
            self.open("kernel", kernels=[make_kernel("linux612"), self.OFFERED])
            self.button("Install").grab_focus()
            if found is not None:
                self.found = found
            with patch.object(window._logger, "exception"):
                self.win.activate_action("win.refresh")
                self.detected(self.detections + 1)
            focus = self.win.get_focus()
            with self.subTest(type(found).__name__):
                self.assertTrue(focus.is_ancestor(self.page()))
                self.assertNotIsInstance(focus, Gtk.ScrolledWindow)

    def test_refresh_keeps_the_place_read(self):
        database = make_database(
            *(make_item(f"driver{number}") for number in range(100)),
            *(
                make_item(f"{brand}-{number}", PeripheralEntry)
                for brand in ("epson", "brother")
                for number in range(100)
            ),
        )
        for page in ("wifi", "printer"):
            self.open(page, database=database)
            self.win.activate_action("win.show-all")
            settle()
            if page == "printer":
                next(w for w in shown(self.page()) if isinstance(w, Gtk.Expander)).emit(
                    "activate"
                )
                settle()
            view = self.win._pages.get_visible_child().get_vadjustment()
            for focused in (page, "sidebar"):
                buttons(self.page(), "Install")[60].grab_focus()
                settle()
                place = view.get_value()
                if focused == "sidebar":
                    self.win._sidebar_buttons[page].grab_focus()
                self.win._refocus_page = False
                detections = self.detections
                self.win._start_detection()
                self.detected(detections + 1)
                with self.subTest(page, focused=focused):
                    self.assertGreater(place, 0)
                    self.assertEqual(view.get_value(), place)
                    self.assertEqual(
                        self.win.get_focus().is_ancestor(self.page()), focused == page
                    )

    def test_refresh_respects_a_moved_focus(self):
        self.open("kernel", kernels=[make_kernel("linux612"), self.OFFERED])
        self.button("Install").grab_focus()
        self.win.refresh()
        self.go("home")
        self.detected(2)
        self.assertIs(self.win.get_focus(), self.win._sidebar_buttons["home"])

    def test_wait_for_plan_returns_focus(self):
        # The wait makes the button insensitive, which takes its focus away.
        self.open("kernel", kernels=[make_kernel("linux612"), self.OFFERED])
        for moved in (False, True):
            button = self.button("Install")
            planned = threading.Event()
            self.addCleanup(planned.set)
            button.grab_focus()
            page, done = self.win._kernel, []
            page.plan_in_background(button, planned.wait, done.append, done.append)
            settle()
            self.assertIsNot(self.win.get_focus(), button)
            wifi = self.win._sidebar_buttons["wifi"]
            if moved:
                wifi.grab_focus()
            planned.set()
            until(lambda done=done: done)
            with self.subTest(moved=moved):
                self.assertIs(self.win.get_focus(), wifi if moved else button)

    def test_plan_without_a_thread_frees_the_button(self):
        self.open("kernel", kernels=[make_kernel("linux612"), self.OFFERED])
        button, page, errors = self.button("Install"), self.win._kernel, []
        no_thread = RuntimeError("can't start new thread")
        with patch.object(threading.Thread, "start", side_effect=no_thread):
            page.plan_in_background(button, self.fail, self.fail, errors.append)
        self.assertEqual(errors, [no_thread])
        self.assertFalse(page.planning())
        self.assertTrue(button.get_sensitive())
        self.assertEqual(button.get_label(), "Install")


class TestInstallRequest(WindowTest):
    """``--install PACKAGE``, sent by a notification."""

    DATABASE = make_database(
        make_item("broadcom-wl", detected=True), make_item("rtl8821ce", detected=True)
    )

    def question(self) -> str:
        until(self.dialog)
        return " ".join(texts(self.dialog()))

    def test_requests_wait_for_first_detection(self):
        self.found = make_detection(database=self.DATABASE)
        self.build()
        for package in ("broadcom-wl", "rtl8821ce", "broadcom-wl"):
            self.win.request_install(package)
        self.detected()
        self.assertIn("Install broadcom-wl?", self.question())
        self.assertEqual(self.win._pages.get_visible_child_name(), "wifi")
        self.answer("Cancel")
        self.assertIn("Install rtl8821ce?", self.question())
        self.answer("Cancel")
        self.assertIsNone(self.dialog())

    @patch("ui.category_page.install_package", return_value=False)
    def test_waits_for_the_operation_before_it(self, install):
        self.open(database=self.DATABASE)
        self.win.request_install("broadcom-wl")
        self.question()
        self.win.request_install("rtl8821ce")
        self.answer("Install")
        progress = self.win.progress_dialog
        until(progress.get_can_close)
        self.assertEqual(install.call_args.kwargs, {"package": "broadcom-wl"})
        self.assertIs(self.dialog(), progress)
        self.answer("Close")
        self.assertIn("Install rtl8821ce?", self.question())

    def test_request_waits_for_open_plan(self):
        self.open("kernel", database=self.DATABASE)
        planned, page = threading.Event(), self.win._kernel
        self.addCleanup(planned.set)
        page.plan_in_background(
            Gtk.Button(),
            planned.wait,
            lambda _plan: window.present_message(page, "The plan", ""),
            self.fail,
        )
        self.win.request_install("broadcom-wl")
        settle()
        self.assertIsNone(self.dialog())
        planned.set()
        self.assertIn("The plan", self.question())
        self.answer("OK")
        self.assertIn("Install broadcom-wl?", self.question())

    def test_looks_again_for_new_device(self):
        self.open()
        with self.assertLogs(level="WARNING"):
            self.win.request_install("broadcom-wl")
        self.detected(2)

    def test_unknown_package_is_named(self):
        for failed_pages, said in (
            (set(), "no-such-driver is not among the drivers"),
            # It may well be offered: detection did not end.
            ({"wifi"}, "Hardware detection failed"),
        ):
            self.open(failed_pages=failed_pages)
            with self.subTest(said), self.assertLogs(level="WARNING"):
                self.win.request_install("no-such-driver")
                self.assertIn(said, self.question())

    def test_installed_driver_is_reported(self):
        self.open(database=make_database(make_item("broadcom-wl", installed=True)))
        self.win.request_install("broadcom-wl")
        self.assertIn("broadcom-wl is already installed.", self.question())

    def test_an_unknown_page_is_logged(self):
        self.open("video")
        with self.assertLogs(level="WARNING"):
            self.win.open_page("no-such-page")
        self.assert_shown("Graphics Drivers")
