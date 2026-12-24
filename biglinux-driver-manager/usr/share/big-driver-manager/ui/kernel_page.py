"""
Big Driver Manager - Kernel Management Page

List-based layout with:
  - Running kernel card at top
  - Secure Boot card (BigLinux, UEFI only)
  - Obsolete kernel alerts
  - Installed kernels in boxed-list
  - Available kernels grouped by type (LTS / Standard / Performance)
"""

import os
import re
from collections.abc import Sequence
from functools import partial
from typing import ClassVar

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.kernel_manager import KernelInstallPlan, KernelManager
from gi.repository import Adw, GLib, Gtk
from utils.accessibility import animations_enabled
from utils.i18n import _, ngettext
from utils.ui_constants import ICON_SIZE_HEADER, ICON_SIZE_ITEM

from ui.base_page import BaseSection, present_message
from ui.kernel_card_builder import (
    KernelTypeInfo,
    classify_kernel,
    shown_version,
    version_sort_key,
)
from ui.secureboot_card import SecureBootCard

_ICONS_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "assets",
    "illustrations",
)

# Row-level icons per kernel type (simpler versions of the header icons).
_ROW_ICONS = {
    "lts": "icon_kernel_row_lts.svg",
    "standard": "icon_kernel_row_standard.svg",
    "xanmod": "icon_kernel_row_xanmod.svg",
    "rt": "icon_kernel_row_rt.svg",
}


class KernelSection(BaseSection):
    """Kernel management page — list-based, grouped by type."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.kernel_manager = KernelManager()
        self._running_kernel_package = ""
        self._all_kernels: list = []
        self._obsolete_kernels: list[dict] = []
        self._repository_errors: list[str] = []
        self._build_page()
        self._show_loading()

    def set_progress_dialog(self, dialog) -> None:
        super().set_progress_dialog(dialog)
        self._secureboot_card.set_progress_dialog(dialog)

    def set_preloaded_data(
        self,
        kernels: list,
        running_pkg: str,
        obsolete: list[dict],
        repository_errors: Sequence[str] = (),
    ) -> None:
        """Receive pre-computed data from window (skip redundant queries).
        *repository_errors* say why the kernels offered are incomplete."""
        self._repository_errors = list(repository_errors)
        self._update_kernel_list(kernels, running_pkg, obsolete)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_page(self) -> None:
        # Running kernel card (prominent)
        self._running_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._running_box.add_css_class("kernel-running-card")
        self._running_box.set_margin_bottom(20)
        self._running_box.set_visible(False)
        self.append(self._running_box)

        # Secure Boot and the anti-cheat boot entry (hidden where unavailable)
        self._secureboot_card = SecureBootCard()
        self.append(self._secureboot_card)

        # Obsolete alerts container
        self._obsolete_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._obsolete_box.set_margin_bottom(20)
        self._obsolete_box.set_visible(False)
        self.append(self._obsolete_box)

        # Installed kernels section — wrapped in styled card
        self._installed_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._installed_card.add_css_class("kernel-installed-card")
        self._installed_card.set_margin_bottom(20)
        self._installed_card.set_visible(False)
        self.append(self._installed_card)

        installed_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        installed_inner.set_margin_start(16)
        installed_inner.set_margin_end(16)
        installed_inner.set_margin_top(14)
        installed_inner.set_margin_bottom(14)
        self._installed_card.append(installed_inner)

        installed_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        installed_icon = Gtk.Image.new_from_file(
            os.path.join(_ICONS_DIR, "icon_kernel_installed.svg")
        )
        installed_icon.set_pixel_size(ICON_SIZE_HEADER)
        installed_icon.set_valign(Gtk.Align.CENTER)
        installed_hdr.append(installed_icon)

        self._installed_label = Gtk.Label(accessible_role=Gtk.AccessibleRole.HEADING)
        self._installed_label.set_markup(
            "<b>" + GLib.markup_escape_text(_("Installed Kernels")) + "</b>"
        )
        self._installed_label.set_halign(Gtk.Align.START)
        self._installed_label.add_css_class("kernel-group-header")
        installed_hdr.append(self._installed_label)
        installed_inner.append(installed_hdr)

        self._installed_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._installed_list.set_visible(False)
        installed_inner.append(self._installed_list)

        # Bulk remove button (for obsolete kernels)
        self._bulk_remove_btn = Gtk.Button(label=_("Remove all obsolete kernels"))
        self._bulk_remove_btn.add_css_class("destructive-action")
        self._bulk_remove_btn.add_css_class("pill")
        self._bulk_remove_btn.set_halign(Gtk.Align.CENTER)
        self._bulk_remove_btn.set_margin_top(4)
        self._bulk_remove_btn.set_margin_bottom(10)
        self._bulk_remove_btn.set_visible(False)
        self._bulk_remove_btn.connect("clicked", self._on_bulk_remove_obsolete)
        self.append(self._bulk_remove_btn)

        # Repositories read only in part (filled with the kernel list)
        self._incomplete_box = Gtk.Box()
        self._incomplete_box.set_margin_bottom(20)
        self._incomplete_box.set_visible(False)
        self.append(self._incomplete_box)

        # Available kernels — grouped
        self._available_container = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=20
        )
        self._available_container.set_visible(False)
        self.append(self._available_container)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _update_kernel_list(
        self,
        kernels: list[dict],
        running_kernel_package: str = "",
        obsolete: list[dict] | None = None,
    ) -> bool:
        self._hide_loading()
        self._running_kernel_package = running_kernel_package
        self._all_kernels = kernels
        self._obsolete_kernels = obsolete or []
        self._rebuild_ui()
        return False

    # ------------------------------------------------------------------
    # UI rebuild
    # ------------------------------------------------------------------

    def _rebuild_ui(self) -> None:
        installed = sorted(
            [k for k in self._all_kernels if k.get("installed")],
            key=version_sort_key,
            reverse=True,
        )
        available = sorted(
            [
                k
                for k in self._all_kernels
                if not k.get("installed") and not k.get("cachyos")
            ],
            key=version_sort_key,
            reverse=True,
        )

        running = None
        other_installed = []
        for k in installed:
            if k["name"] == self._running_kernel_package:
                running = k
            else:
                other_installed.append(k)

        # Running kernel card
        self._build_running_card(running)
        self._secureboot_card.refresh()

        # Obsolete alerts
        self._build_obsolete_alerts()

        # Installed list (excluding running)
        self._clear_box(self._installed_list)
        has_installed = len(other_installed) > 0
        self._installed_card.set_visible(has_installed)
        self._installed_list.set_visible(has_installed)

        num_removable = len(other_installed)
        for k in other_installed:
            row = self._build_installed_row(k, num_removable)
            self._installed_list.append(row)

        # Available kernels — grouped
        self._build_incomplete_notice()
        self._build_available_groups(available)

    def _build_incomplete_notice(self) -> None:
        """Say that the kernels offered are not all there are, and why."""
        self._clear_box(self._incomplete_box)
        self._incomplete_box.set_visible(bool(self._repository_errors))
        if not self._repository_errors:
            return
        card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        card.add_css_class("alert-card")
        card.set_hexpand(True)
        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_pixel_size(24)
        icon.set_valign(Gtk.Align.CENTER)
        icon.update_property([Gtk.AccessibleProperty.LABEL], [_("Warning")])
        card.append(icon)

        info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        info.set_hexpand(True)
        message = Gtk.Label(
            label=_(
                "The kernel list is incomplete: the package repositories could "
                "not be read."
            ),
            wrap=True,
            xalign=0,
        )
        info.append(message)
        details = Gtk.Label(
            label="\n".join(self._repository_errors),
            wrap=True,
            xalign=0,
            selectable=True,
        )
        details.add_css_class("dim-label")
        details.add_css_class("caption")
        info.append(details)
        card.append(info)

        retry = Gtk.Button(label=_("Try Again"))
        retry.set_valign(Gtk.Align.CENTER)
        retry.connect("clicked", self._on_retry_repositories)
        card.append(retry)
        self._incomplete_box.append(card)

    def _on_retry_repositories(self, button: Gtk.Button) -> None:
        # The refresh replaces the notice, button included.
        button.set_child(Adw.Spinner())
        self._request_refresh()

    def _build_running_card(self, running: dict | None) -> None:
        """Build the prominent running kernel card with gradient style."""
        self._clear_box(self._running_box)
        if not running:
            self._running_box.set_visible(False)
            return

        self._running_box.set_visible(True)
        ktype = classify_kernel(running)

        # Inner padding
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        inner.set_margin_start(20)
        inner.set_margin_end(20)
        inner.set_margin_top(18)
        inner.set_margin_bottom(18)

        # Title row with icon and in-use pill
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_file(
            os.path.join(_ICONS_DIR, "icon_kernel_running.svg")
        )
        icon.set_pixel_size(ICON_SIZE_HEADER)
        icon.set_valign(Gtk.Align.CENTER)
        title_row.append(icon)

        title = Gtk.Label()
        title.set_markup("<b>" + GLib.markup_escape_text(_("Kernel in use")) + "</b>")
        title.set_halign(Gtk.Align.START)
        title.add_css_class("title-4")
        title_row.append(title)

        # In-use pill badge
        in_use = Gtk.Label(label=_("In Use"))
        in_use.add_css_class("in-use-pill")
        in_use.set_halign(Gtk.Align.END)
        in_use.set_valign(Gtk.Align.CENTER)
        in_use.set_hexpand(True)

        # Info button before the pill
        mm = self._kernel_major_minor(running)
        if mm:
            # Spacer to push info+pill to the right
            spacer = Gtk.Box()
            spacer.set_hexpand(True)
            title_row.append(spacer)
            in_use.set_hexpand(False)
            title_row.append(self._build_info_button(running, mm))

        title_row.append(in_use)

        inner.append(title_row)

        # Kernel name and version
        name_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        name_row.set_margin_top(8)
        name_lbl = Gtk.Label()
        name_lbl.set_markup(
            f"<big><b>{GLib.markup_escape_text(running['name'])}</b></big>  "
            f"<small>{GLib.markup_escape_text(shown_version(running))}</small>"
        )
        name_lbl.set_halign(Gtk.Align.START)
        name_row.append(name_lbl)

        inner.append(name_row)

        # Type description
        desc = Gtk.Label(label=ktype.type_desc)
        desc.set_halign(Gtk.Align.START)
        desc.set_wrap(True)
        desc.add_css_class("dim-label")
        inner.append(desc)

        # Full description
        full = Gtk.Label(label=ktype.full_desc)
        full.set_halign(Gtk.Align.START)
        full.set_wrap(True)
        full.add_css_class("dim-label")
        full.add_css_class("caption")
        full.set_margin_top(4)
        inner.append(full)

        self._running_box.append(inner)

    def _build_obsolete_alerts(self) -> None:
        """Build alert cards for obsolete kernels."""
        self._clear_box(self._obsolete_box)
        obsolete = self._obsolete_kernels
        has_obsolete = len(obsolete) > 0
        self._obsolete_box.set_visible(has_obsolete)
        self._bulk_remove_btn.set_visible(len(obsolete) > 1)

        if not has_obsolete:
            return

        # Section heading
        heading = Gtk.Label(accessible_role=Gtk.AccessibleRole.HEADING)
        heading.set_markup(
            "<b>"
            + GLib.markup_escape_text(_("Obsolete Kernels — Removal Recommended"))
            + "</b>"
        )
        heading.set_halign(Gtk.Align.START)
        heading.set_margin_start(4)
        self._obsolete_box.append(heading)

        for k in obsolete:
            card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            card.add_css_class("alert-card")
            card.add_css_class("warning")

            icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
            icon.set_pixel_size(24)
            icon.set_valign(Gtk.Align.CENTER)
            icon.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [_("Warning")],
            )
            card.append(icon)

            info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            info.set_hexpand(True)
            name_lbl = Gtk.Label()
            name_lbl.set_markup(
                f"<b>{GLib.markup_escape_text(k['name'])}</b>  <small>{GLib.markup_escape_text(k['version'])}</small>"
            )
            name_lbl.set_halign(Gtk.Align.START)
            info.append(name_lbl)

            desc = Gtk.Label(label=_("No longer receives security updates"))
            desc.set_halign(Gtk.Align.START)
            desc.add_css_class("dim-label")
            desc.add_css_class("caption")
            info.append(desc)
            card.append(info)

            btn = Gtk.Button(label=_("Remove"))
            btn.add_css_class("destructive-action")
            btn.set_valign(Gtk.Align.CENTER)
            btn.set_tooltip_text(_("Remove kernel {}").format(k["name"]))
            btn.connect("clicked", self._on_remove_clicked, k)
            card.append(btn)

            self._obsolete_box.append(card)

    def _build_installed_row(self, kernel: dict, total_removable: int) -> Gtk.Box:
        """Build a card-style row for an installed (non-running) kernel."""
        ktype = classify_kernel(kernel)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_valign(Gtk.Align.CENTER)
        row.add_css_class("purpose-pkg-row")

        # Type icon (xanmod takes priority over lts)
        row.append(self._row_type_icon(ktype))

        # Text column
        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_col.set_hexpand(True)

        # Title row: kernel name + badges
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title_lbl = Gtk.Label(label=kernel["name"])
        title_lbl.set_xalign(0)
        title_row.append(title_lbl)
        for badge_text, badge_style in ktype.badge_entries:
            title_row.append(self._create_badge(badge_text, badge_style))
        text_col.append(title_row)

        subtitle_parts = [shown_version(kernel)]
        if ktype.type_desc:
            subtitle_parts.append(ktype.type_desc)
        sub_lbl = Gtk.Label(label=" · ".join(subtitle_parts))
        sub_lbl.set_xalign(0)
        sub_lbl.set_wrap(True)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("caption")
        text_col.append(sub_lbl)

        row.append(text_col)

        # Info button for kernelnewbies (before action button)
        mm = self._kernel_major_minor(kernel)
        if mm:
            row.append(self._build_info_button(kernel, mm))

        if total_removable <= 1:
            safe_lbl = Gtk.Label(label=_("Last backup"))
            safe_lbl.add_css_class("dim-label")
            safe_lbl.add_css_class("caption")
            safe_lbl.set_tooltip_text(
                _("At least one backup kernel must remain installed")
            )
            safe_lbl.set_valign(Gtk.Align.CENTER)
            row.append(safe_lbl)

        if kernel.get("source") == "manual":
            # pacman can't remove what it didn't install
            manual_lbl = Gtk.Label(label=_("Not removable here"))
            manual_lbl.add_css_class("dim-label")
            manual_lbl.add_css_class("caption")
            manual_lbl.set_tooltip_text(
                _(
                    "Installed outside the package manager. Remove its files "
                    "from /boot and /usr/lib/modules the same way it was installed."
                )
            )
            manual_lbl.set_valign(Gtk.Align.CENTER)
            row.append(manual_lbl)
            return row

        btn = Gtk.Button(label=_("Remove"))
        btn.add_css_class("destructive-action")
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_tooltip_text(_("Remove kernel {}").format(kernel["name"]))
        btn.connect("clicked", self._on_remove_clicked, kernel)
        row.append(btn)

        return row

    _GROUP_DESCRIPTIONS: ClassVar = {
        "kernel-group-big": _(
            "The BigLinux kernel (big-kernel), optimized for gaming and general "
            "use (BORE, Clang ThinLTO, Intel fixes). It is installed alongside "
            "your current kernel."
        ),
        "kernel-group-lts": _(
            "Recommended for most users. These kernels receive "
            "security updates for years and are thoroughly tested."
        ),
        "kernel-group-standard": _(
            "Always up to date with the latest features and hardware support. "
            "Good if you need the newest drivers."
        ),
        "kernel-group-xanmod": _(
            "Tuned for gaming and desktop responsiveness. "
            "A good option for daily use with extra performance."
        ),
        "kernel-group-rt": _(
            "Built for audio/video production needing precise timing. "
            "May be incompatible with some drivers (e.g. NVIDIA). "
            "Only for advanced users."
        ),
        "kernel-group-testing": _(
            "Previews of the next kernel version, for testing. "
            "Not recommended for daily use."
        ),
    }

    _GROUP_ICONS: ClassVar = {
        "kernel-group-big": "icon_kernel_xanmod.svg",
        "kernel-group-lts": "icon_kernel_lts.svg",
        "kernel-group-standard": "icon_kernel_standard.svg",
        "kernel-group-xanmod": "icon_kernel_xanmod.svg",
        "kernel-group-rt": "icon_kernel_rt.svg",
        "kernel-group-testing": "icon_kernel_standard.svg",
    }

    def _build_available_groups(self, available: list[dict]) -> None:
        """Build available kernels grouped by type, each in a styled card."""
        self._clear_box(self._available_container)
        if not available:
            self._available_container.set_visible(False)
            return

        self._available_container.set_visible(True)

        # Classify kernels by type
        buckets: dict[str, list[dict]] = {
            "kernel-group-big": [],
            "kernel-group-lts": [],
            "kernel-group-standard": [],
            "kernel-group-xanmod": [],
            "kernel-group-rt": [],
            "kernel-group-testing": [],
        }
        for k in available:
            ktype = classify_kernel(k)
            if ktype.is_testing:
                buckets["kernel-group-testing"].append(k)
            elif ktype.is_big:
                buckets["kernel-group-big"].append(k)
            elif ktype.is_rt:
                buckets["kernel-group-rt"].append(k)
            elif ktype.is_xanmod:
                buckets["kernel-group-xanmod"].append(k)
            elif ktype.is_lts:
                buckets["kernel-group-lts"].append(k)
            else:
                buckets["kernel-group-standard"].append(k)

        groups = [
            ("BigLinux", "kernel-group-big"),
            (_("LTS — Long Term Support (Recommended)"), "kernel-group-lts"),
            (_("Standard"), "kernel-group-standard"),
            (_("Xanmod (Performance)"), "kernel-group-xanmod"),
            (_("Real-Time (Advanced)"), "kernel-group-rt"),
            (_("Testing (Release Candidates)"), "kernel-group-testing"),
        ]

        for group_title, css_class in groups:
            kernels = buckets[css_class]
            if kernels:
                card = self._build_group_card(group_title, kernels, css_class)
                self._available_container.append(card)

    def _build_group_card(
        self, group_title: str, kernels: list[dict], css_class: str
    ) -> Gtk.Box:
        """Build a single group card with header, description, and kernel rows."""
        group_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        group_card.add_css_class(css_class)

        group_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        group_inner.set_margin_start(16)
        group_inner.set_margin_end(16)
        group_inner.set_margin_top(14)
        group_inner.set_margin_bottom(14)
        group_card.append(group_inner)

        # Header
        group_hdr = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon_file = self._GROUP_ICONS.get(css_class)
        if icon_file:
            grp_icon = Gtk.Image.new_from_file(os.path.join(_ICONS_DIR, icon_file))
            grp_icon.set_pixel_size(ICON_SIZE_HEADER)
            grp_icon.set_valign(Gtk.Align.CENTER)
            group_hdr.append(grp_icon)

        label = Gtk.Label(accessible_role=Gtk.AccessibleRole.HEADING)
        label.set_markup(f"<b>{GLib.markup_escape_text(group_title)}</b>")
        label.set_halign(Gtk.Align.START)
        label.add_css_class("kernel-group-header")
        group_hdr.append(label)
        group_inner.append(group_hdr)

        # Description
        desc_text = self._GROUP_DESCRIPTIONS.get(css_class, "")
        if desc_text:
            desc_lbl = Gtk.Label(label=desc_text)
            desc_lbl.set_halign(Gtk.Align.START)
            desc_lbl.set_wrap(True)
            desc_lbl.add_css_class("dim-label")
            desc_lbl.add_css_class("caption")
            desc_lbl.set_margin_bottom(4)
            group_inner.append(desc_lbl)

        # Kernel rows
        rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        for k in kernels:
            rows_box.append(self._build_available_row(k))

        # RT kernels are hidden by default behind a toggle
        if css_class == "kernel-group-rt":
            self._build_rt_toggle(group_inner, rows_box, len(kernels))
        else:
            group_inner.append(rows_box)

        return group_card

    def _build_rt_toggle(self, parent: Gtk.Box, rows_box: Gtk.Box, count: int) -> None:
        """Build the RT kernel toggle button with revealer."""
        toggle_btn = Gtk.Button()
        toggle_btn.add_css_class("flat")
        toggle_btn.set_halign(Gtk.Align.START)
        toggle_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        toggle_icon = Gtk.Image.new_from_icon_name("pan-end-symbolic")
        toggle_lbl = Gtk.Label(
            label=ngettext(
                "Show {} available kernel", "Show {} available kernels", count
            ).format(count)
        )
        toggle_box.append(toggle_icon)
        toggle_box.append(toggle_lbl)
        toggle_btn.set_child(toggle_box)
        toggle_btn.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [toggle_lbl.get_label()],
        )

        revealer = Gtk.Revealer()
        if animations_enabled():
            revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        else:
            revealer.set_transition_type(Gtk.RevealerTransitionType.NONE)
        revealer.set_reveal_child(False)
        revealer.set_child(rows_box)

        def _on_rt_toggle(
            btn,
            rev=revealer,
            cnt=count,
            ico=toggle_icon,
            lbl=toggle_lbl,
        ):
            revealed = rev.get_reveal_child()
            rev.set_reveal_child(not revealed)
            if revealed:
                ico.set_from_icon_name("pan-end-symbolic")
                lbl.set_label(
                    ngettext(
                        "Show {} available kernel", "Show {} available kernels", cnt
                    ).format(cnt)
                )
            else:
                ico.set_from_icon_name("pan-down-symbolic")
                lbl.set_label(_("Hide available kernels"))
            btn.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [lbl.get_label()],
            )

        toggle_btn.connect("clicked", _on_rt_toggle)
        parent.append(toggle_btn)
        parent.append(revealer)

    def _build_available_row(self, kernel: dict) -> Gtk.Box:
        """Build a card-style row for an available kernel."""
        ktype = classify_kernel(kernel)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        row.set_valign(Gtk.Align.CENTER)
        row.add_css_class("purpose-pkg-row")

        row.append(self._row_type_icon(ktype))

        # Text column
        text_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text_col.set_hexpand(True)

        # Title row: kernel name + badges
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        title_lbl = Gtk.Label(label=kernel["name"])
        title_lbl.set_xalign(0)
        title_row.append(title_lbl)
        for badge_text, badge_style in ktype.badge_entries:
            title_row.append(self._create_badge(badge_text, badge_style))
        text_col.append(title_row)

        subtitle_parts = [kernel["version"]]
        if ktype.type_desc:
            subtitle_parts.append(ktype.type_desc)
        sub_lbl = Gtk.Label(label=" · ".join(subtitle_parts))
        sub_lbl.set_xalign(0)
        sub_lbl.set_wrap(True)
        sub_lbl.add_css_class("dim-label")
        sub_lbl.add_css_class("caption")
        text_col.append(sub_lbl)

        row.append(text_col)

        # Info button for kernelnewbies (before install button)
        mm = self._kernel_major_minor(kernel)
        if mm:
            row.append(self._build_info_button(kernel, mm))

        btn = Gtk.Button(label=_("Install"))
        if not ktype.is_testing:
            btn.add_css_class("suggested-action")
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_tooltip_text(_("Install kernel {}").format(kernel["name"]))
        btn.connect("clicked", self._on_install_clicked, kernel)
        row.append(btn)

        return row

    # ------------------------------------------------------------------
    # Actions: install
    # ------------------------------------------------------------------

    def _on_install_clicked(self, button: Gtk.Button, kernel: dict) -> None:
        self._plan_in_background(
            button,
            partial(self.kernel_manager.plan_kernel_install, kernel["name"]),
            partial(self._confirm_kernel_install, kernel, button),
            partial(self._kernel_plan_failed, kernel["name"]),
        )

    def _kernel_plan_failed(self, kernel_name: str, error: Exception) -> None:
        present_message(
            self.get_root(),
            _("{} can't be installed yet").format(kernel_name),
            str(error),
        )

    def _confirm_kernel_install(
        self, kernel: dict, button: Gtk.Button, plan: KernelInstallPlan
    ) -> None:
        kernel_name = kernel["name"]
        if not plan.allowed:
            present_message(
                self.get_root(),
                _("{} can't be installed yet").format(kernel_name),
                plan.blocked_reason,
            )
            return
        packages = plan.packages

        pkg_list = "\n".join(f"  • {p}" for p in packages)
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Install {}").format(kernel_name))
        dialog.set_body(
            _(
                "Your current kernel stays installed; you can choose between "
                "them in the boot menu (GRUB).\n\n"
                "The following packages will be installed:"
            )
        )

        pkg_label = Gtk.Label(label=pkg_list)
        pkg_label.set_halign(Gtk.Align.START)
        pkg_label.set_margin_start(12)
        dialog.set_extra_child(pkg_label)

        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("install", _("Install"))
        dialog.set_response_appearance("install", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_install_response, kernel, button, packages)
        dialog.present(self.get_root())

    def _on_install_response(
        self,
        _dialog: Adw.AlertDialog,
        response: str,
        kernel: dict,
        button: Gtk.Button,
        packages: list[str],
    ) -> None:
        if response != "install":
            return
        button.set_sensitive(False)
        self.start_package_operation(
            self.kernel_manager,
            _("Installing {}").format(kernel["name"]),
            partial(self.kernel_manager.install_kernel, kernel, packages=packages),
            partial(self._install_complete, button),
        )

    def _install_complete(
        self, button: Gtk.Button, success: bool, hint: str | None
    ) -> None:
        button.set_sensitive(True)
        self._finish(
            success,
            _("Kernel installed successfully.\nYou may need to reboot to use it."),
            _("Kernel installation failed.\nCheck the terminal output for details."),
            hint,
        )

    # ------------------------------------------------------------------
    # Actions: remove
    # ------------------------------------------------------------------

    def _on_remove_clicked(self, button: Gtk.Button, kernel: dict) -> None:
        self._plan_in_background(
            button,
            partial(self._removal_plan, kernel["name"]),
            partial(self._confirm_kernel_remove, kernel, button),
            partial(self._removal_plan_failed, kernel["name"]),
        )

    def _removal_plan(self, kernel_name: str) -> tuple[list[str], str]:
        """The packages removing *kernel_name* takes, and the running kernel's
        package among them ("" for none). Both ask pacman."""
        packages = [
            kernel_name,
            *self.kernel_manager.get_modules_for_remove(kernel_name),
        ]
        return packages, self.kernel_manager.running_kernel_in(packages)

    def _removal_plan_failed(self, kernel_name: str, error: Exception) -> None:
        present_message(
            self.get_root(), _("{} can't be removed").format(kernel_name), str(error)
        )

    def _confirm_kernel_remove(
        self, kernel: dict, button: Gtk.Button, plan: tuple[list[str], str]
    ) -> None:
        kernel_name = kernel["name"]
        packages, running = plan
        # By name and by the package that owns the running image: the
        # running kernel is never removed (remove_kernels() refuses it too).
        if kernel_name == self._running_kernel_package or running:
            present_message(
                self.get_root(),
                _("Cannot Remove Running Kernel"),
                _(
                    "This kernel is currently in use. Boot into a different kernel first."
                ),
            )
            return

        # Check if this is the last backup kernel
        installed_others = [
            k
            for k in self._all_kernels
            if k.get("installed") and k["name"] != self._running_kernel_package
        ]
        is_last_backup = len(installed_others) <= 1

        pkg_list = "\n".join(f"  • {p}" for p in packages)
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Remove {}").format(kernel_name))

        if is_last_backup:
            dialog.set_body(
                _(
                    "⚠ This is your last backup kernel. "
                    "If the running kernel fails, you will have no fallback.\n\n"
                    "The following packages will be removed:"
                )
            )
        else:
            dialog.set_body(_("The following packages will be removed:"))

        pkg_label = Gtk.Label(label=pkg_list)
        pkg_label.set_halign(Gtk.Align.START)
        pkg_label.set_margin_start(12)
        dialog.set_extra_child(pkg_label)

        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_remove_response, kernel, button, packages)
        dialog.present(self.get_root())

    def _on_remove_response(
        self,
        _dialog: Adw.AlertDialog,
        response: str,
        kernel: dict,
        button: Gtk.Button,
        packages: list[str],
    ) -> None:
        if response != "remove":
            return
        button.set_sensitive(False)
        self.start_package_operation(
            self.kernel_manager,
            _("Removing {}").format(kernel["name"]),
            partial(self.kernel_manager.remove_kernels, [kernel], packages=packages),
            partial(self._remove_complete, button),
        )

    def _remove_complete(
        self, button: Gtk.Button, success: bool, hint: str | None
    ) -> None:
        button.set_sensitive(True)
        self._finish(
            success,
            _("Kernel removed successfully."),
            _("Kernel removal failed.\nCheck the terminal output for details."),
            hint,
        )

    # ------------------------------------------------------------------
    # Bulk remove obsolete
    # ------------------------------------------------------------------

    def _on_bulk_remove_obsolete(self, _button: Gtk.Button) -> None:
        if not self._obsolete_kernels:
            return
        names = ", ".join(k["name"] for k in self._obsolete_kernels)
        dialog = Adw.AlertDialog()
        dialog.set_heading(_("Remove Obsolete Kernels"))
        dialog.set_body_use_markup(True)
        dialog.set_body(
            _(
                "Remove all obsolete kernels?\n\n<b>{}</b>\n\n"
                "These kernels no longer receive security updates."
            ).format(GLib.markup_escape_text(names))
        )
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("remove", _("Remove All"))
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_bulk_remove_response)
        dialog.present(self.get_root())

    def _on_bulk_remove_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        kernels = list(self._obsolete_kernels)
        if response != "remove" or not kernels:
            return
        self.start_package_operation(
            self.kernel_manager,
            _("Remove Obsolete Kernels"),
            partial(self.kernel_manager.remove_kernels, kernels),
            self._bulk_remove_complete,
        )

    def _bulk_remove_complete(self, success: bool, hint: str | None) -> None:
        self._finish(
            success,
            _("All obsolete kernels removed successfully."),
            _("Kernel removal failed.\nCheck the terminal output for details."),
            hint,
        )

    def _finish(
        self,
        success: bool,
        success_message: str,
        failure_message: str,
        hint: str | None,
    ) -> None:
        """The result of a kernel operation; every page refreshes."""
        self._report_operation_result(
            success, success_message, failure_message, hint, reboot=True
        )
        self._request_refresh()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _kernel_major_minor(kernel: dict) -> str | None:
        """Extract major.minor version from kernel version string."""
        version = kernel.get("version", "")
        m = re.match(r"(\d+)\.(\d+)", version)
        return f"{m.group(1)}.{m.group(2)}" if m else None

    @staticmethod
    def _build_info_button(kernel: dict, major_minor: str) -> Gtk.Button:
        """Build a circular info button that opens kernelnewbies."""
        url = f"https://kernelnewbies.org/Linux_{major_minor}"
        btn = Gtk.Button()
        btn.set_icon_name("help-about-symbolic")
        btn.add_css_class("flat")
        btn.add_css_class("circular")
        btn.set_valign(Gtk.Align.CENTER)
        btn.set_tooltip_text(_("What's new in Linux {}").format(major_minor))
        btn.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("What's new in Linux {}").format(major_minor)],
        )
        btn.connect(
            "clicked",
            lambda _b, u=url: Gtk.UriLauncher(uri=u).launch(
                _b.get_root(), None, None, None
            ),
        )
        return btn

    @staticmethod
    def _row_type_icon(ktype: KernelTypeInfo) -> Gtk.Image:
        """Return an SVG icon matching the kernel type."""
        if ktype.is_xanmod or ktype.is_cachyos or ktype.is_big:
            key = "xanmod"
        elif ktype.is_lts:
            key = "lts"
        elif ktype.is_rt:
            key = "rt"
        else:
            key = "standard"
        img = Gtk.Image.new_from_file(os.path.join(_ICONS_DIR, _ROW_ICONS[key]))
        img.set_pixel_size(ICON_SIZE_ITEM)
        return img

    @staticmethod
    def _clear_box(box: Gtk.Box) -> None:
        from utils.gtk_helpers import clear_box

        clear_box(box)
