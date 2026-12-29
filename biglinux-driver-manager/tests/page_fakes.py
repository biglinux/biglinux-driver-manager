"""What the tests of several pages share: entries, answers to dialogs, package
operations that run at once, and searches in what a page shows."""

import importlib.util
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from core import pamac_window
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
from gi.repository import Adw
from gi_fakes import shown_alerts
from ui import window
from ui.detection import Detection

_APP_DIR = Path(__file__).resolve().parents[1] / "usr/share/big-driver-manager"

AMD = GraphicsCard("amd", "Phoenix1 [Radeon 780M]", "amdgpu")
NVIDIA = GraphicsCard("nvidia", "TU116 [GeForce GTX 1660 Ti]", "nvidia")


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


def make_detection(**facts) -> Detection:
    """What a computer with nothing special shows."""
    defaults = {
        "database": DriverDatabase(),
        "installed": {},
        "offered": None,
        "sync_age_days": None,
        "wired_links": [],
        "cards": [AMD],
        "video_drivers": [],
        "mesa_variants": [
            {"id": "stable", "name": "mesa", "detect_package": "mesa", "active": True}
        ],
        "video_problem": None,
        "kernels": [make_kernel("linux612")],
        "running_kernel": "linux612",
        "repository_errors": [],
        "failed_pages": set(),
    }
    return Detection(**defaults | facts)


def build_window():
    """The main window, its first detection not started."""
    app = SimpleNamespace(add_action=MagicMock())
    with patch.object(window.GLib, "idle_add", return_value=1):
        return window.KernelManagerWindow(application=app)


def load_script(name: str):
    """The module of a program file whose name is no module name."""
    spec = importlib.util.spec_from_file_location(name, _APP_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ProgressSpy:
    """A progress dialog that keeps what it was told."""

    def __init__(self) -> None:
        self.shown, self.statuses, self.output = [], [], []
        self.success, self.errors = [], []
        self.show_progress = self.shown.append
        self.set_status = self.statuses.append
        self.append_terminal_output = self.output.append
        self.show_success = self.success.append
        self.show_error = self.errors.append


class RebootRoot(Adw.ApplicationWindow):
    """A window that keeps whether a page asked for a restart."""

    reboot_shown = False

    def show_reboot_banner(self) -> None:
        self.reboot_shown = True

    def focus_lost(self) -> bool:
        return False


@contextmanager
def pamac(*, refused: str = ""):
    """Operations run at once, and Pamac's window applies what they ask or
    fails with the reason *refused*. Gives the list of what it was asked."""
    asked: list[dict] = []

    def apply(operation: Operation, **packages) -> bool:
        asked.append(packages)
        return operation.fail(refused) if refused else True

    with (
        patch.object(Operation, "start", Operation.run),
        patch.object(pamac_window, "apply", apply),
    ):
        yield asked


def confirm(ask, *args):
    """Call *ask* and confirm the one question it shows, which is returned."""
    with shown_alerts() as alerts:
        ask(*args)
    [alert] = alerts
    alert.answer("confirm")
    return alert


def action_buttons(widget, label: str) -> list:
    """Buttons showing *label* anywhere below *widget*."""
    found = []
    for child in getattr(widget, "_children", []):
        if type(child).__name__ == "Button" and child.get_label() == label:
            found.append(child)
        found.extend(action_buttons(child, label))
    return found


def shown_texts(widget) -> list[str]:
    """The texts of *widget* and of everything below it that is visible."""
    texts = [
        text
        for text in (getattr(widget, "_text", ""), getattr(widget, "_subtitle", ""))
        if text
    ]
    for child in getattr(widget, "_children", []):
        if getattr(child, "_visible", True):
            texts.extend(shown_texts(child))
    return texts
