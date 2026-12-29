"""The window that offers the drivers this computer lacks."""

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.driver_matching import Suggestion
from gi.repository import Adw, Gtk

from ui.categories import CATEGORIES
from ui.descriptions import translate_description
from ui.i18n import _, ngettext
from ui.launch import open_driver_manager
from ui.state_file import add_ignored
from ui.widgets import (
    ICON_SIZE_ROW,
    SUGGESTED,
    heading,
    note,
    package_row,
    padded_box,
    theme_icon,
)

_ICONS = {category.id: category.icon for category in CATEGORIES}


class DriverNotice(Adw.ApplicationWindow):
    def __init__(
        self, application: Adw.Application, found: list[Suggestion], ignored_file: str
    ) -> None:
        super().__init__(
            application=application,
            title=_("Driver Manager"),
            default_width=480,
            resizable=False,
        )
        self._found = found
        self._ignored_file = ignored_file
        count = len(found)

        page = padded_box(spacing=16, sides=24, ends=20)
        page.append(
            heading(ngettext("Driver available", "Drivers available", count), "title-1")
        )
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for suggestion in found:
            entry = suggestion.entry
            details = (
                translate_description(entry.description),
                _("Package: {}").format(entry.package),
            )
            rows.append(
                package_row(
                    theme_icon(_ICONS[entry.category], ICON_SIZE_ROW),
                    suggestion.device_name or entry.name,
                    "\n".join(filter(None, details)),
                )
            )
        page.append(
            Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER,
                propagate_natural_height=True,
                max_content_height=320,
                child=rows,
            )
        )
        page.append(
            note(
                ngettext(
                    "Open Driver Manager to review and install this driver.",
                    "Open Driver Manager to review and install these drivers.",
                    count,
                )
            )
        )
        self._ignore = Gtk.CheckButton(
            label=ngettext(
                "Don't alert for this device again",
                "Don't alert for these devices again",
                count,
            )
        )
        page.append(self._ignore)

        close = Gtk.Button(label=_("Close"))
        close.connect("clicked", lambda _button: self.close())
        manage = Gtk.Button(label=_("Open Driver Manager"), css_classes=(SUGGESTED,))
        manage.connect("clicked", lambda _button: self._open_manager())
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.END)
        buttons.append(close)
        buttons.append(manage)
        page.append(buttons)

        toolbar = Adw.ToolbarView(content=page)
        toolbar.add_top_bar(Adw.HeaderBar(show_title=False))
        self.set_content(toolbar)
        self.set_default_widget(manage)
        self.set_focus(manage)
        self.connect("close-request", self._on_close_request)

    def _open_manager(self) -> None:
        # One driver opens with its question already asked; the home page lists
        # several.
        if len(self._found) == 1:
            open_driver_manager(self, "--install", self._found[0].entry.package)
        else:
            open_driver_manager(self)
        self.close()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        if self._ignore.get_active():
            add_ignored(self._ignored_file, *(s.key for s in self._found))
        return False
