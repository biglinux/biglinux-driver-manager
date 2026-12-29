"""
Installed Drivers Page — consolidated view of all installed drivers.

Groups installed items by category (Video, Wi-Fi, Kernel, etc.) so
the user can see at a glance everything that is currently active.
"""

from dataclasses import dataclass
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.driver_database import DriverEntry
from core.gpu_drivers import VideoDriver
from core.kernels import KernelInfo
from gi.repository import Adw, GLib, Gtk
from utils.desc_translate import translate_description
from utils.gtk_helpers import clear_box
from utils.i18n import _, ngettext
from utils.ui_constants import ICON_SIZE_ITEM

from ui.base_page import BaseSection, needs_reboot
from ui.kernel_card_builder import shown_version
from ui.mesa_data import _MESA_HUMAN_NAMES, _init_mesa_names

# Category display order and metadata: (id, icon, label)
_INSTALLED_CATEGORIES = [
    ("kernel", "utilities-terminal-symbolic", _("Kernels")),
    ("video", "video-display-symbolic", _("Video / GPU")),
    ("wifi", "network-wireless-symbolic", _("Wi-Fi")),
    ("ethernet", "network-wired-symbolic", _("Ethernet")),
    ("bluetooth", "bluetooth-symbolic", _("Bluetooth")),
    ("dvb", "tv-symbolic", _("DVB / TV")),
    ("sound", "audio-speakers-symbolic", _("Audio")),
    ("webcam", "camera-web-symbolic", _("Webcam")),
    ("touchscreen", "input-touchpad-symbolic", _("Touchscreen")),
    ("printer", "printer-symbolic", _("Printers")),
    ("printer3d", "printer-symbolic", _("3D Printers")),
    ("scanner", "scanner-symbolic", _("Scanners")),
    ("other", "application-x-firmware-symbolic", _("Other")),
]


@dataclass
class _Row:
    name: str
    details: str
    # What this page can remove; the kernel and video pages remove the others.
    entry: DriverEntry | None = None


class InstalledPage(BaseSection):
    """Consolidated page showing every installed driver grouped by category."""

    def __init__(self) -> None:
        super().__init__()
        self._create_content()
        self._show_loading()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _create_content(self) -> None:
        # Page header — matches category_page header scale (size='large').
        title_lbl = Gtk.Label(accessible_role=Gtk.AccessibleRole.HEADING)
        title_lbl.set_markup(
            f"<span size='large' weight='bold'>"
            f"{GLib.markup_escape_text(_('Installed Drivers'))}</span>"
        )
        title_lbl.set_halign(Gtk.Align.START)
        title_lbl.set_margin_start(4)
        title_lbl.set_margin_bottom(4)
        self.append(title_lbl)

        desc_lbl = Gtk.Label(
            label=_(
                "All drivers and firmware currently installed on your system, "
                "grouped by category."
            )
        )
        desc_lbl.set_halign(Gtk.Align.START)
        desc_lbl.set_wrap(True)
        desc_lbl.add_css_class("dim-label")
        desc_lbl.set_margin_start(4)
        desc_lbl.set_margin_bottom(12)
        self.append(desc_lbl)

        # Summary label
        self._summary_label = Gtk.Label()
        self._summary_label.set_halign(Gtk.Align.START)
        self._summary_label.add_css_class("dim-label")
        self._summary_label.add_css_class("caption")
        self._summary_label.set_margin_start(4)
        self._summary_label.set_margin_bottom(12)
        self._summary_label.set_visible(False)
        self.append(self._summary_label)

        # Container for per-category Adw.PreferencesGroup blocks.
        self._list_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        self.append(self._list_box)

        # Empty state
        self._empty_status = Adw.StatusPage()
        self._empty_status.set_icon_name("emblem-ok-symbolic")
        self._empty_status.set_title(_("No extra drivers installed"))
        self._empty_status.set_description(
            _("Your system is using only default drivers.")
        )
        self._empty_status.set_valign(Gtk.Align.CENTER)
        self._empty_status.set_vexpand(True)
        self._empty_status.set_visible(False)
        self.append(self._empty_status)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def set_installed_data(
        self,
        *,
        entries: list[DriverEntry],
        kernels: list[KernelInfo],
        running_kernel: str,
        video_drivers: list[VideoDriver],
        mesa_variants: list[dict],
    ) -> None:
        self._hide_loading()
        groups = {category: [] for category, *_rest in _INSTALLED_CATEGORIES}
        for kernel in kernels:
            version = shown_version(kernel)
            if kernel["name"] == running_kernel:
                version = f"{_('Running')} · {version}"
            groups["kernel"].append(_Row(kernel["name"], version))
        for driver in video_drivers:
            if driver.installed:
                groups["video"].append(_Row(driver.display_name, driver.info))
        _init_mesa_names()
        for variant in mesa_variants:
            if variant["active"]:
                title = _MESA_HUMAN_NAMES[variant["id"]]["title"]
                groups["video"].append(_Row(variant["detect_package"], title))
        for entry in entries:
            if entry.installed:
                details = entry.detected_device_name or translate_description(
                    entry.description
                )
                if entry.detected:
                    details = f"{_('Detected')} · {details}"
                groups[entry.category].append(_Row(entry.name, details, entry))
        self._show_groups(groups)

    # ------------------------------------------------------------------
    # UI rebuild
    # ------------------------------------------------------------------

    def _show_groups(self, groups: "dict[str, list[_Row]]") -> None:
        clear_box(self._list_box)
        for category, icon_name, label in _INSTALLED_CATEGORIES:
            if groups[category]:
                self._list_box.append(
                    self._build_category_group(label, icon_name, groups[category])
                )
        total = sum(map(len, groups.values()))
        self._empty_status.set_visible(total == 0)
        self._list_box.set_visible(total > 0)
        self._summary_label.set_visible(total > 0)
        used = sum(1 for rows in groups.values() if rows)
        self._summary_label.set_text(
            ngettext("{} installed driver", "{} installed drivers", total).format(total)
            + " · "
            + ngettext("{} category", "{} categories", used).format(used)
        )

    def _build_category_group(
        self,
        cat_label: str,
        icon_name: str,
        items: list[_Row],
    ) -> Adw.PreferencesGroup:
        """Build an Adw.PreferencesGroup for a single category.

        Matches the visual idiom used by category_page (boxed-list of
        Adw.ActionRow): title in the group header, per-row prefix icon and
        optional remove-button suffix.
        """
        group = Adw.PreferencesGroup()
        group.set_title(cat_label)
        # Put the count in the group description slot so it aligns with the
        # standard Adwaita group layout instead of a bespoke header bar.
        group.set_description(
            GLib.markup_escape_text(
                ngettext("{} installed", "{} installed", len(items)).format(len(items))
            )
        )
        # Left-edge accent for visual parity with kernel/mesa/purpose cards.
        group.add_css_class("installed-group")

        for item in items:
            group.add(self._build_action_row(item, icon_name))

        return group

    def _build_action_row(self, item: _Row, icon_name: str) -> Adw.ActionRow:
        row = Adw.ActionRow(use_markup=False, title=item.name, subtitle=item.details)
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(ICON_SIZE_ITEM)
        row.add_prefix(icon)
        if item.entry is not None:
            btn = Gtk.Button(label=_("Remove"))
            btn.add_css_class("destructive-action")
            btn.add_css_class("flat")
            btn.set_valign(Gtk.Align.CENTER)
            btn.set_tooltip_text(_("Remove {}").format(item.entry.package))
            btn.connect("clicked", self._on_remove_clicked, item.entry)
            row.add_suffix(btn)
        return row

    # ------------------------------------------------------------------
    # Remove action
    # ------------------------------------------------------------------

    def _on_remove_clicked(self, _btn: Gtk.Button, item: DriverEntry) -> None:
        self._confirm_driver_removal(item.package, partial(self._on_complete, item))

    def _on_complete(
        self,
        item: DriverEntry,
        success: bool,
        reason: str,
    ) -> None:
        # A failed transaction may have installed or removed packages.
        self._request_refresh()
        self._report_operation_result(
            success,
            _("Operation completed successfully."),
            _("Operation failed. Check logs for details."),
            reason,
            reboot=needs_reboot(item),
        )
