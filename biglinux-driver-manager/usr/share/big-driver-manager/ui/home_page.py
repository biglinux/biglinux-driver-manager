"""The first page: whether anything on this computer needs attention."""

from functools import partial
from typing import TYPE_CHECKING

import gi

gi.require_version("Gtk", "4.0")
from core import pamac_window
from core.driver_database import FirmwareEntry, PeripheralEntry
from core.driver_matching import Suggestion
from gi.repository import GLib, Gtk

from ui import video_problem
from ui.base_page import BasePage
from ui.dialogs import present_confirmation
from ui.i18n import _, ngettext
from ui.video_packages import VideoPackage, VideoSetup
from ui.widgets import (
    ICON_SIZE_HEADER,
    ICON_SIZE_ROW,
    SUGGESTED,
    action_button,
    alert_card,
    badge,
    clear_box,
    heading,
    illustration,
    note,
    package_row,
    padded_box,
    section_card,
    theme_icon,
)

if TYPE_CHECKING:
    from ui.detection import Detection
    from ui.progress_dialog import ProgressDialog

# Older than this, the package database may name versions the mirrors dropped.
_STALE_SYNC_DAYS = 14


def _intro_card(image: str, title: str, text: str, color: str) -> Gtk.Box:
    card = Gtk.Box(css_classes=("card", "hero-card", color))
    content = padded_box(spacing=10, sides=20, ends=16)
    content.set_hexpand(True)
    header = Gtk.CenterBox(start_widget=illustration(image, ICON_SIZE_HEADER))
    label = heading(title, "title-3")
    label.set_justify(Gtk.Justification.CENTER)
    header.set_center_widget(label)
    content.append(header)
    description = note(text)
    description.set_justify(Gtk.Justification.CENTER)
    description.set_xalign(0.5)
    content.append(description)
    card.append(content)
    return card


def _page_button(label: str, page: str) -> Gtk.Button:
    return Gtk.Button(
        label=label,
        action_name="win.show-page",
        action_target=GLib.Variant("s", page),
        css_classes=("pill", SUGGESTED),
    )


class HomePage(BasePage):
    def __init__(self, progress_dialog: "ProgressDialog") -> None:
        super().__init__(progress_dialog, spacing=16)
        # Repaired on disk this run: the running driver keeps showing the
        # problem until the restart.
        self._repaired_problems: set[str] = set()

    def show_found(self, found: "Detection", setup: VideoSetup) -> None:
        clear_box(self)
        self._append_introduction()
        problem = found.video_problem
        if problem is not None and problem[0] not in self._repaired_problems:
            self.append(self._problem_card(*problem))
        self._append_alerts(found)
        missing, installed = setup.recommended()
        if missing or installed:
            brands = ", ".join(sorted({c.brand for c in found.cards if c.brand}))
            self.append(self._recommended_card(missing, installed, brands))

    def _append_introduction(self) -> None:
        cards = Gtk.Box(spacing=16, homogeneous=True)
        cards.append(
            _intro_card(
                "banner_kernel.svg",
                _("What is the kernel?"),
                _(
                    "The kernel is the heart of your operating system. "
                    "It controls your processor, memory, and all hardware. "
                    "Most drivers already come built-in with the kernel."
                ),
                "hero-blue",
            )
        )
        cards.append(
            _intro_card(
                "banner_drivers.svg",
                _("What are drivers?"),
                _(
                    "Drivers allow each device, like your graphics card, "
                    "Wi-Fi, or sound, to communicate with the system. "
                    "If everything is already working, you probably "
                    "don't need to change anything."
                ),
                "hero-green",
            )
        )
        self.append(cards)

    def _problem_card(self, problem: str, title: str, explanation: str) -> Gtk.Box:
        """This boot's video problem and its fix."""
        card, content = section_card(
            theme_icon("dialog-warning-symbolic", ICON_SIZE_HEADER, "warning"),
            _("Suggested fix for a detected problem"),
            edge="edge-yellow",
        )
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, hexpand=True)
        text.append(
            Gtk.Label(label=title, xalign=0, wrap=True, css_classes=("heading",))
        )
        body = note(explanation)
        body.set_selectable(True)
        text.append(body)
        if problem in video_problem.REPAIRABLE:
            button = Gtk.Button(
                label=_("Repair driver"), css_classes=("pill", SUGGESTED)
            )
            button.connect("clicked", self._on_repair, problem)
        else:
            button = _page_button(_("Manage"), "video")
        button.set_valign(Gtk.Align.CENTER)
        row = Gtk.Box(spacing=12)
        row.append(text)
        row.append(button)
        content.append(row)
        return card

    def _on_repair(self, button: Gtk.Button, problem: str) -> None:
        # One repair at a time: the driver is looked up before Pamac opens.
        button.set_sensitive(False)
        video_problem.start_repair(self, problem, partial(self._on_repaired, problem))

    def _on_repaired(self, problem: str, success: bool, reason: str) -> None:
        if success:
            self._repaired_problems.add(problem)
        self.report_operation(
            success,
            video_problem.success_text(problem),
            _("Repairing the driver failed."),
            reason,
            restart=True,
        )
        self.activate_action("win.refresh")

    def _append_alerts(self, found: "Detection") -> None:
        if found.failed_pages:
            self.append(
                alert_card(
                    _("Hardware detection failed. Check system logs for details."),
                    button=Gtk.Button(
                        label=_("Try Again"),
                        action_name="win.detect-again",
                        css_classes=("pill", SUGGESTED),
                    ),
                )
            )
        for suggestion in found.suggestions:
            self.append(self._suggestion_alert(suggestion))
        for kernel in found.kernels:
            if kernel.get("obsolete"):
                self.append(
                    alert_card(
                        _(
                            "Kernel {} is obsolete: it no longer receives security updates."
                        ).format(kernel["name"]),
                        button=_page_button(_("Manage"), "kernel"),
                    )
                )
        if found.sync_age_days is not None and found.sync_age_days >= _STALE_SYNC_DAYS:
            days = int(found.sync_age_days)
            self.append(
                alert_card(
                    ngettext(
                        "The package database was last updated {} day ago. "
                        "Update your system before installing drivers to avoid "
                        "download failures and missing packages.",
                        "The package database was last updated {} days ago. "
                        "Update your system before installing drivers to avoid "
                        "download failures and missing packages.",
                        days,
                    ).format(days),
                    info=True,
                )
            )

    @staticmethod
    def _suggestion_alert(suggestion: Suggestion) -> Gtk.Box:
        entry = suggestion.entry
        peripheral = isinstance(entry, PeripheralEntry)
        if peripheral:
            # Many print and scan without the maker's driver.
            text = _("{} may need its driver, which is available: {}").format(
                suggestion.device_name or entry.name, entry.package
            )
        elif isinstance(entry, FirmwareEntry):
            text = _("A device lacks its firmware, which is available: {}").format(
                entry.package
            )
        else:
            text = _(
                "{} has no driver loaded. A compatible driver is available: {}"
            ).format(suggestion.device_name or entry.name, entry.package)
        return alert_card(
            text,
            button=_page_button(_("Go to drivers"), entry.category),
            info=peripheral,
        )

    def _recommended_card(
        self, missing: list[VideoPackage], installed: list[VideoPackage], brands: str
    ) -> Gtk.Box:
        total = len(missing) + len(installed)
        if missing:
            description = ngettext(
                "{missing} of {total} recommended packages is not installed.",
                "{missing} of {total} recommended packages are not installed.",
                len(missing),
            )
        else:
            description = ngettext(
                "The recommended video package for your {vendor} hardware is "
                "installed.",
                "All {total} recommended video packages for your {vendor} "
                "hardware are installed.",
                total,
            )
        card, content = section_card(
            illustration("icon_recommended.svg", ICON_SIZE_HEADER),
            _("Recommended for your hardware"),
            description.format(missing=len(missing), total=total, vendor=brands),
            "edge-blue",
        )
        for package in missing:
            row = package_row(
                illustration(package.icon, ICON_SIZE_ROW),
                package.name,
                package.description,
            )
            row.append(
                action_button(
                    _("Install"),
                    _("Install {}").format(package.name),
                    self._on_install,
                    package,
                )
            )
            content.append(row)
        if len(missing) > 1:
            names = [package.name for package in missing]
            install_all = Gtk.Button(
                label=ngettext(
                    "Install all {} recommended",
                    "Install all {} recommended",
                    len(names),
                ).format(len(names)),
                halign=Gtk.Align.START,
                css_classes=(SUGGESTED,),
            )
            install_all.connect("clicked", self._on_install_all, names)
            content.append(install_all)
        if installed:
            content.append(self._installed_list(installed))
        return card

    @staticmethod
    def _installed_list(installed: list[VideoPackage]) -> Gtk.Expander:
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for package in installed:
            row = package_row(
                illustration(package.icon, ICON_SIZE_ROW),
                package.name,
                package.description,
            )
            row.append(badge(_("Installed"), "success"))
            rows.append(row)
        return Gtk.Expander(
            label=_("Already installed ({})").format(len(installed)), child=rows
        )

    def _on_install(self, _button: Gtk.Button, package: VideoPackage) -> None:
        self.ask_install(
            package.name,
            partial(pamac_window.apply, install=[package.name]),
            package.description,
        )

    def _on_install_all(self, _button: Gtk.Button, names: list[str]) -> None:
        count = len(names)
        present_confirmation(
            self,
            _("Install Recommended Packages"),
            _("The following packages will be installed:"),
            _("Install All"),
            partial(
                self.change_packages,
                ngettext(
                    "Installing {} package", "Installing {} packages", count
                ).format(count),
                partial(pamac_window.apply, install=names),
                _("The recommended packages were installed."),
                _("Package installation failed."),
                restart=False,
            ),
            packages=names,
        )
