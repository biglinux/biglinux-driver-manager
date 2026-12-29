"""The program as a person meets it: a window on a computer the test describes,
what it shows and what pressing its buttons does."""

import importlib.util
import threading
import time
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from unittest.mock import patch

from core import mesa_variants, pamac_window, secureboot
from core.driver_database import (
    DriverDatabase,
    DriverEntry,
    DriverModule,
    FirmwareEntry,
    PeripheralEntry,
)
from core.graphics_cards import GraphicsCard
from core.kernels import KernelInfo
from core.operation import Operation
from gi.repository import Adw, Gdk, Gio, GLib, Gtk
from ui import window
from ui.detection import Detection

_APP_DIR = Path(__file__).resolve().parents[1] / "usr/share/big-driver-manager"

AMD = GraphicsCard("amd", "Phoenix1 [Radeon 780M]", "amdgpu")
NVIDIA = GraphicsCard("nvidia", "TU116 [GeForce GTX 1660 Ti]", "nvidia")

Adw.init()
Gtk.Settings.get_default().set_property("gtk-enable-animations", False)


def make_item(name: str, kind: type[DriverEntry] = DriverModule, **facts):
    """The database entry of *name*, saying only what the test cares about."""
    defaults = {"category": "wifi", "description": "", "package": name}
    if kind is DriverModule:
        defaults["ids"] = {}
    elif kind is FirmwareEntry:
        defaults["files"] = frozenset()
    elif kind is PeripheralEntry:
        defaults["category"] = "printer"
    return kind(name=name, **defaults | facts)


def make_kernel(name: str, version="6.12.1-1", *, installed=True, **facts):
    return KernelInfo(name=name, version=version, installed=installed, **facts)


def make_database(*items: DriverEntry) -> DriverDatabase:
    return DriverDatabase(
        modules=[i for i in items if isinstance(i, DriverModule)],
        firmware=[i for i in items if isinstance(i, FirmwareEntry)],
        printers=[i for i in items if i.category == "printer"],
        scanners=[i for i in items if i.category == "scanner"],
    )


def make_detection(**facts) -> Detection:
    """What a computer with nothing special shows."""
    defaults = {
        "database": DriverDatabase(),
        "suggestions": [],
        "installed": {"mesa": "26.1-1"},
        "offered": None,
        "sync_age_days": None,
        "wired_links": [],
        "cards": [AMD],
        "video_drivers": [],
        "mesa_variant": mesa_variants.find("stable"),
        "video_problem": None,
        "kernels": [make_kernel("linux612")],
        "running_kernel": "linux612",
        "repository_errors": [],
        "failed_pages": set(),
    }
    return Detection(**defaults | facts)


def load_script(name: str):
    """The module of a program file whose name is no module name."""
    spec = importlib.util.spec_from_file_location(name, _APP_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def until(condition: Callable[[], object], timeout: float = 10) -> None:
    """Run the main loop until *condition*, which another thread may bring, and
    what came with it is on the screen."""
    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("What the test waits for did not happen")
        if not context.iteration(False):
            time.sleep(0.001)
    settle()


def until_idle() -> None:
    """Wait for the work the program left in the background."""
    until(lambda: threading.active_count() == 1)


def settle() -> None:
    """Let GTK do all it has pending, frames included: a display nobody looks
    at is asked for one a few times a second."""
    context = GLib.MainContext.default()
    for _frame in range(3):
        while context.pending():
            context.iteration(False)
        for toplevel in Gtk.Window.list_toplevels():
            if toplevel.get_mapped():
                clock = toplevel.get_frame_clock()
                clock.emit("update")
                clock.emit("layout")


def shown(root: Gtk.Widget) -> Iterator[Gtk.Widget]:
    """*root* and what it shows, from top to bottom."""
    yield root
    child = root.get_first_child()
    while child is not None:
        if child.get_visible() and child.get_child_visible():
            yield from shown(child)
        child = child.get_next_sibling()


def texts(root: Gtk.Widget) -> list[str]:
    return [
        w.get_text() for w in shown(root) if isinstance(w, Gtk.Label) and w.get_text()
    ]


def buttons(root: Gtk.Widget, label: str) -> list[Gtk.Button]:
    return [
        w
        for w in shown(root)
        if isinstance(w, Gtk.Button)
        and label in (w.get_label(), *(texts(w) if w.get_label() is None else ()))
    ]


def press(button: Gtk.Button) -> None:
    """Click *button*, as long as a person could."""
    if not (button.get_mapped() and button.is_sensitive()):
        raise AssertionError(f"{button.get_label()!r} cannot be pressed")
    button.emit("clicked")
    settle()


def press_key(widget: Gtk.Widget, key: int) -> bool:
    """Give *key* to *widget*'s own key controllers."""
    return any(
        controller.emit("key-pressed", key, 0, Gdk.ModifierType(0))
        for controller in list(widget.observe_controllers())
        if isinstance(controller, Gtk.EventControllerKey)
    )


class WindowTest(unittest.TestCase):
    """A test of the program's window. Detection finds what the test says, and
    Pamac applies what it is asked for, or refuses for the reason *refused*."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = Adw.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
        cls.app.register(None)

    def setUp(self) -> None:
        self.asked: list[dict] = []
        self.refused = ""
        self.found: Detection | Exception = make_detection()
        self.win: window.MainWindow | None = None
        for stub in (
            patch.object(window, "detect", self._detect),
            patch.object(window, "detect_network_printers", return_value=[]),
            patch.object(window.lts_kernels, "refresh"),
            patch.object(pamac_window, "apply", self._apply),
            patch.object(
                secureboot, "current_state", return_value=secureboot.UNAVAILABLE
            ),
        ):
            stub.start()
            self.addCleanup(stub.stop)
        self.addCleanup(self.close)

    def close(self) -> None:
        if self.win is not None:
            # A thread that outlived the test would meet the real computer.
            until_idle()
            self.win.destroy()
            self.win = None

    def _detect(self) -> Detection:
        self.detections += 1
        if isinstance(self.found, Exception):
            raise self.found
        return self.found

    def _apply(self, operation: Operation, **packages) -> bool:
        self.asked.append(packages)
        return operation.fail(self.refused) if self.refused else True

    def build(self, width: int = 1280) -> window.MainWindow:
        """The window, its detection running."""
        self.close()
        self.detections = 0
        self.win = window.MainWindow(application=self.app)
        self.win.set_default_size(width, 720)
        self.win.present()
        return self.win

    def open(self, page: str = "home", width: int = 1280, **facts):
        """The window on *page*, its detection done."""
        self.found = make_detection(**facts)
        self.build(width)
        self.detected()
        self.go(page)
        return self.win

    def detected(self, times: int = 1) -> None:
        """Wait until the window has shown *times* detections."""
        until(lambda: self.detections >= times and not self.win._detecting)

    def go(self, page: str) -> None:
        self.win.open_page(page)
        settle()

    def page(self) -> Gtk.Widget:
        """What the window shows beside its sidebar."""
        return self.win._page_state

    def assert_shown(self, *expected: str) -> None:
        found = "\n".join(texts(self.page()))
        for text in expected:
            self.assertIn(text, found)

    def assert_not_shown(self, *unexpected: str) -> None:
        found = "\n".join(texts(self.page()))
        for text in unexpected:
            self.assertNotIn(text, found)

    def button(self, label: str, about: str = "") -> Gtk.Button:
        """The one button with *label* on the page whose tooltip names *about*."""
        [found] = [
            button
            for button in buttons(self.page(), label)
            if about in (button.get_tooltip_text() or "")
        ]
        return found

    def dialog(self) -> Adw.Dialog | None:
        return self.win.get_visible_dialog()

    def ask(self, label: str, about: str = "") -> Adw.Dialog:
        """Press a button of the page; the question or message it brings."""
        press(self.button(label, about))
        until(self.dialog)
        self.assertIsNot(self.dialog(), self.win.progress_dialog)
        return self.dialog()

    def answer(self, label: str) -> None:
        """Press a button of the dialog open."""
        [button] = buttons(self.dialog(), label)
        press(button)

    def result(self) -> tuple[bool, str]:
        """Whether the operation running succeeds, and what is said of it; its
        dialog is closed."""
        progress = self.win.progress_dialog
        until(lambda: self.dialog() is progress and progress.get_can_close())
        succeeded = progress._state.get_visible_child_name() == "success"
        said = progress._status.get_text()
        self.answer("Close")
        self.detected()
        return succeeded, said

    def restart_recommended(self) -> bool:
        return self.win._restart_banner.get_revealed()
