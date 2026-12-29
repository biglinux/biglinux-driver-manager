"""Every driver installed, by category."""

import gi
from core.driver_database import DriverEntry
from core.gpu_drivers import VideoDriver
from core.kernels import KernelInfo

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw

from ui.base_page import BasePage
from ui.categories import CATEGORIES
from ui.category_page import takes_restart
from ui.descriptions import translate_description
from ui.i18n import _, ngettext
from ui.kernel_types import shown_version
from ui.progress_dialog import ProgressDialog
from ui.video_packages import VARIANT_TEXTS
from ui.widgets import (
    DESTRUCTIVE,
    ICON_SIZE_ROW,
    action_button,
    clear_box,
    heading,
    note,
    theme_icon,
)


def _row(icon: str, name: str, details: str) -> Adw.ActionRow:
    row = Adw.ActionRow(use_markup=False, title=name, subtitle=details)
    row.add_prefix(theme_icon(icon, ICON_SIZE_ROW))
    return row


class InstalledPage(BasePage):
    """The kernel and video pages remove what they list; this one removes the
    drivers of the other categories."""

    def __init__(self, progress_dialog: ProgressDialog) -> None:
        super().__init__(progress_dialog, spacing=12)

    def show_found(
        self,
        *,
        entries: list[DriverEntry],
        kernels: list[KernelInfo],
        running_kernel: str,
        video_drivers: list[VideoDriver],
        mesa_variant: dict,
    ) -> None:
        groups = [
            (_("Kernels"), self._kernel_rows(kernels, running_kernel)),
            (_("Video / GPU"), self._video_rows(video_drivers, mesa_variant)),
        ]
        for category in CATEGORIES:
            rows = [
                self._driver_row(category.icon, entry)
                for entry in entries
                if entry.installed and entry.category == category.id
            ]
            groups.append((category.title, rows))
        groups = [(title, rows) for title, rows in groups if rows]

        clear_box(self)
        self.append(heading(_("Installed Drivers"), "title-2"))
        total = sum(len(rows) for _title, rows in groups)
        self.append(
            note(
                " · ".join(
                    (
                        ngettext(
                            "{} installed driver", "{} installed drivers", total
                        ).format(total),
                        ngettext("{} category", "{} categories", len(groups)).format(
                            len(groups)
                        ),
                    )
                )
            )
        )
        for title, rows in groups:
            group = Adw.PreferencesGroup(title=title)
            for row in rows:
                group.add(row)
            self.append(group)

    @staticmethod
    def _kernel_rows(kernels: list[KernelInfo], running: str) -> list[Adw.ActionRow]:
        rows = []
        for kernel in kernels:
            details = shown_version(kernel)
            if kernel["name"] == running:
                details = f"{_('Running')} · {details}"
            rows.append(_row("utilities-terminal-symbolic", kernel["name"], details))
        return rows

    @staticmethod
    def _video_rows(drivers: list[VideoDriver], variant: dict) -> list[Adw.ActionRow]:
        icon = "video-display-symbolic"
        rows = [
            _row(
                icon,
                driver.display_name,
                _("Proprietary") if driver.is_nvidia else _("Open Source"),
            )
            for driver in drivers
            if driver.installed
        ]
        title, _description = VARIANT_TEXTS[variant["id"]]
        return [*rows, _row(icon, variant["detect_package"], title)]

    def _driver_row(self, icon: str, entry: DriverEntry) -> Adw.ActionRow:
        details = entry.detected_device_name or translate_description(entry.description)
        if entry.detected:
            details = f"{_('Detected')} · {details}"
        row = _row(icon, entry.name, details)
        row.add_suffix(
            action_button(
                _("Remove"),
                _("Remove {}").format(entry.package),
                lambda _button: self.ask_removal(
                    entry.package, restart=takes_restart(entry)
                ),
                style=DESTRUCTIVE,
            )
        )
        return row
