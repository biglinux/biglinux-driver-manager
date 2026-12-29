"""The page of one kind of device: its drivers, those this computer needs
first."""

from collections.abc import Sequence
from functools import partial
from itertools import batched
from typing import TypeGuard

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.devices import WiredLink
from core.driver_database import DriverEntry, DriverModule, PeripheralEntry
from core.driver_installer import install_package
from core.secureboot import secure_boot_enabled
from gi.repository import Adw, GLib, Gtk

from ui.base_page import SECURE_BOOT_NOTICE, BasePage
from ui.categories import Category
from ui.descriptions import translate_description
from ui.dialogs import present_message
from ui.i18n import _, ngettext
from ui.progress_dialog import ProgressDialog
from ui.widgets import (
    DESTRUCTIVE,
    ICON_SIZE_ROW,
    SUGGESTED,
    action_button,
    badge,
    clear_box,
    heading,
    note,
    package_row,
    theme_icon,
)

AUR_NOTICE = _(
    "This package is not in the official repositories. It will be built "
    "from the AUR on your computer, which can take several minutes. The "
    "distribution does not review it."
)

# From this many drivers on, the list is grouped by brand and can be searched.
_LONG_LIST = 20
_SEARCHABLE_LIST = 5
_ROWS_AT_ONCE = 20

# The brand of a package, by how its name starts.
_BRANDS = {
    "brother": "Brother",
    "brscan": "Brother",
    "epson": "Epson",
    "iscan": "Epson",
    "canon": "Canon",
    "cnijfilter": "Canon",
    "scangearmp": "Canon",
    "hp": "HP",
    "samsung": "Samsung",
    "pantum": "Pantum",
    "kyocera": "Kyocera",
    "ricoh": "Ricoh",
    "xerox": "Xerox",
    "lexmark": "Lexmark",
    "konica": "Konica Minolta",
    "dell": "Dell",
    "oki": "OKI",
    "cura": "Ultimaker",
    "libsane": "SANE",
}


def _brand(item: DriverEntry) -> str:
    name = item.name.lower()
    return next(
        (brand for prefix, brand in _BRANDS.items() if name.startswith(prefix)),
        _("Other"),
    )


def _works_already(item: DriverEntry) -> TypeGuard[DriverModule]:
    """The device runs a driver built into the kernel. Another one is not
    suggested: only Show all lists it."""
    return isinstance(item, DriverModule) and bool(item.device_driver)


def _is_suggested(item: DriverEntry) -> bool:
    return item.detected and not _works_already(item)


def _order(item: DriverEntry) -> tuple:
    return (
        not _is_suggested(item),
        not item.detected_device_name,
        item.installed,
        item.name.lower(),
    )


def _brand_order(group: tuple[str, list[DriverEntry]]) -> tuple:
    brand, items = group
    return (
        not any(map(_is_suggested, items)),
        not any(item.installed for item in items),
        -len(items),
        brand,
    )


def _counts(items: Sequence[DriverEntry]) -> str:
    total = len(items)
    detected = sum(map(_is_suggested, items))
    installed = sum(item.installed for item in items)
    parts = [ngettext("{} driver", "{} drivers", total).format(total)]
    if detected:
        parts.append(ngettext("{} detected", "{} detected", detected).format(detected))
    if installed:
        parts.append(
            ngettext("{} installed", "{} installed", installed).format(installed)
        )
    return " · ".join(parts)


def takes_restart(item: DriverEntry) -> bool:
    """A kernel module or firmware is loaded on the next boot; a printer or
    scanner driver works at once."""
    return not isinstance(item, PeripheralEntry)


class CategoryPage(BasePage):
    def __init__(self, progress_dialog: ProgressDialog, category: Category) -> None:
        super().__init__(progress_dialog, spacing=12)
        self._category = category
        self._items: list[DriverEntry] = []
        self._show_all = False
        # The brands someone opened or closed, which a new list keeps.
        self._opened: dict[str, bool] = {}
        # Counts the lists shown: rows still to come stop with theirs.
        self._list_number = 0

        self.append(heading(category.title, "title-2"))
        self.append(note(f"{category.description} {category.advice}".strip()))
        self._links = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False)
        self.append(self._links)

        # Escape reaches the entry, not the window: it clears the search.
        self._search = Gtk.SearchEntry(
            placeholder_text=_("Search drivers"), visible=False
        )
        self._search.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Search drivers")]
        )
        self._search.connect("search-changed", lambda _entry: self._rebuild())
        self._search.connect("stop-search", lambda entry: entry.set_text(""))
        self.append(self._search)

        self._network_search = Gtk.Box(
            spacing=8, halign=Gtk.Align.CENTER, visible=False
        )
        self._network_search.append(Adw.Spinner())
        self._network_search.append(
            note(_("Searching for printers on the network…"), "caption")
        )
        self.append(self._network_search)

        self._list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.append(self._list)

    def show_found(self, items: Sequence[DriverEntry]) -> None:
        self._items = sorted(items, key=_order)
        self._search.set_visible(len(items) > _SEARCHABLE_LIST)
        self._rebuild()

    def set_show_all(self, show_all: bool) -> None:
        self._show_all = show_all
        self._rebuild()

    def set_searching_network(self, searching: bool) -> None:
        self._network_search.set_visible(searching)

    def show_links(self, links: list[WiredLink]) -> None:
        """Whether each wired adapter works and has a cable: most people who
        open the Ethernet page need no driver."""
        clear_box(self._links)
        for link in links:
            if link.carrier is None:
                state = _("Interface disabled")
            elif not link.carrier:
                state = _(
                    "No cable or link detected. Check the cable and the "
                    "router/switch port: no extra driver is needed."
                )
            else:
                state = _("Cable connected")
                if link.speed_mbps:
                    state += " · " + _("{} Mb/s").format(link.speed_mbps)
            self._links.append(
                package_row(
                    theme_icon(self._category.icon, ICON_SIZE_ROW),
                    _("Adapter {}: working (driver {})").format(
                        link.interface, link.driver or _("unknown")
                    ),
                    state,
                )
            )
        self._links.set_visible(bool(links))

    def find_item(self, package: str) -> DriverEntry | None:
        return next((item for item in self._items if item.package == package), None)

    def prompt_install(self, item: DriverEntry) -> None:
        """Ask to install *item*, as a notification requested."""
        if item.installed:
            present_message(
                self,
                _("Install Driver"),
                _("{} is already installed.").format(item.package),
            )
        else:
            self._on_install(None, item)

    def _selected(self) -> list[DriverEntry]:
        """What the search, or else the Show all switch, lets through."""
        query = self._search.get_text().strip().lower()
        if query and self._search.get_visible():
            return [
                item
                for item in self._items
                if query
                in " ".join(
                    (
                        _brand(item),
                        item.name,
                        item.description,
                        item.package,
                        item.detected_device_name or "",
                    )
                ).lower()
            ]
        return [
            item
            for item in self._items
            if self._show_all or _is_suggested(item) or item.installed
        ]

    def _rebuild(self) -> None:
        self._list_number += 1
        # As tall as it was until the last batch of rows, after which this runs:
        # shorter in between, the page would lose the place it was read at.
        self._list.set_size_request(-1, self._list.get_height())
        GLib.idle_add(self._list.set_size_request, -1, -1, priority=GLib.PRIORITY_LOW)
        clear_box(self._list)
        shown = self._selected()
        searching = bool(self._search.get_visible() and self._search.get_text().strip())
        if not shown:
            self._list.append(self._empty_state(searching))
            return
        self._list.append(note(_counts(shown), "caption"))
        brands: dict[str, list[DriverEntry]] = {}
        if len(self._items) > _LONG_LIST:
            for item in shown:
                brands.setdefault(_brand(item), []).append(item)
        if len(brands) > 1:
            for brand, items in sorted(brands.items(), key=_brand_order):
                self._list.append(self._brand_group(brand, items, searching))
        else:
            self._list.append(self._rows(shown))
        if not searching and len(shown) < len(self._items):
            self._list.append(self._show_all_offer())

    def _empty_state(self, searching: bool) -> Adw.StatusPage:
        if searching:
            return Adw.StatusPage(
                icon_name="system-search-symbolic",
                title=_("No matching drivers"),
                description=_("No driver in this category matches the search."),
            )
        page = Adw.StatusPage(
            icon_name="dialog-information-symbolic",
            title=_("No drivers needed for this category"),
            description=_(
                "No drivers in this category were detected as necessary "
                "for your hardware."
            ),
        )
        if self._items:
            page.set_child(self._show_all_button())
        return page

    def _show_all_button(self) -> Gtk.Button:
        label = Gtk.Label(
            label=_("Show drivers without detected compatibility"),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        return Gtk.Button(
            child=label,
            halign=Gtk.Align.CENTER,
            action_name="win.show-all",
            css_classes=("pill", SUGGESTED),
        )

    def _show_all_offer(self) -> Gtk.Box:
        offer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=24)
        text = note(_("No other compatible drivers were detected in this category."))
        text.set_xalign(0.5)
        text.set_justify(Gtk.Justification.CENTER)
        offer.append(text)
        offer.append(self._show_all_button())
        return offer

    def _brand_group(
        self, brand: str, items: list[DriverEntry], searching: bool
    ) -> Gtk.Expander:
        """The rows are built when the group first opens: Printers has
        hundreds."""
        title = Gtk.Label(wrap=True, xalign=0)
        title.set_markup(
            f"<b>{GLib.markup_escape_text(brand)}</b>  "
            f"<small>{GLib.markup_escape_text(_counts(items))}</small>"
        )
        label = Gtk.Box(spacing=8)
        label.append(theme_icon(self._category.icon, ICON_SIZE_ROW))
        label.append(title)
        group = Gtk.Expander(label_widget=label, margin_bottom=4)

        def fill(*_args) -> None:
            if group.get_expanded() and group.get_child() is None:
                group.set_child(self._rows(items))

        group.connect("notify::expanded", fill)
        needed = any(_is_suggested(i) or i.installed for i in items)
        group.set_expanded(searching or self._opened.get(brand, needed))
        if not searching:
            group.connect(
                "notify::expanded",
                lambda *_args: self._opened.update({brand: group.get_expanded()}),
            )
        return group

    def _rows(self, items: list[DriverEntry]) -> Gtk.Box:
        """The first rows at once; the others follow while the window answers:
        a search of the printers can find hundreds."""
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        batches = batched(items, _ROWS_AT_ONCE)
        shown_with = self._list_number

        def append_batch() -> bool:
            batch = next(batches, ())
            for item in batch:
                rows.append(self._row(item))
            return bool(batch) and shown_with == self._list_number

        append_batch()
        GLib.idle_add(append_batch)
        return rows

    def _row(self, item: DriverEntry) -> Gtk.Box:
        works_already = _works_already(item) and not item.installed
        if works_already:
            status = [
                _("Not needed: device already works with built-in driver {}").format(
                    item.device_driver
                )
            ]
        else:
            status = [_("Detected")] if item.detected else []
            if item.installed:
                status.append(_("Installed"))
            elif item.detected:
                status.append(_("Not installed"))
        if item.package != item.name:
            status.append(_("Package: {}").format(item.package))
        details = (
            " · ".join(status),
            item.detected_device_name,
            translate_description(item.description),
        )
        row = package_row(
            theme_icon(self._category.icon, ICON_SIZE_ROW),
            item.name,
            "\n".join(filter(None, details)),
        )
        if item.in_repo is False:
            aur = badge("AUR", "warning")
            aur.set_tooltip_text(AUR_NOTICE)
            row.append(aur)
        if item.installed:
            row.append(
                action_button(
                    _("Remove"),
                    _("Remove {}").format(item.package),
                    self._on_remove,
                    item,
                    style=DESTRUCTIVE,
                )
            )
        else:
            row.append(
                action_button(
                    _("Install"),
                    _("Install {}").format(item.package),
                    self._on_install,
                    item,
                    style="" if works_already else SUGGESTED,
                )
            )
        return row

    def _on_install(self, _button: Gtk.Button | None, item: DriverEntry) -> None:
        notes = []
        if _works_already(item):
            notes.append(
                _(
                    "Your device already works with the built-in driver {}, which is "
                    "the recommended option. Only install this third-party driver to "
                    "work around a specific problem: it may conflict with the "
                    "built-in one."
                ).format(item.device_driver)
            )
        if "dkms" in item.package and secure_boot_enabled():
            notes.append(SECURE_BOOT_NOTICE)
        if item.in_repo is False:
            notes.append(AUR_NOTICE)
        self.ask_install(
            item.package,
            partial(install_package, package=item.package),
            *notes,
            restart=takes_restart(item),
        )

    def _on_remove(self, _button: Gtk.Button, item: DriverEntry) -> None:
        self.ask_removal(item.package, restart=takes_restart(item))
