"""The main window: the sidebar, the pages and the detection that fills them."""

import threading
from collections.abc import Callable, Iterator

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core import lts_kernels
from core.constants import APP_NAME
from core.logging_config import get_logger
from core.network_printers import (
    NetworkPrinter,
    detect_network_printers,
    match_network_printers,
)
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango

from ui.categories import CATEGORIES
from ui.category_page import CategoryPage
from ui.detection import Detection, detect
from ui.dialogs import present_message
from ui.home_page import HomePage
from ui.i18n import _, pgettext
from ui.installed_page import InstalledPage
from ui.kernel_page import KernelPage
from ui.progress_dialog import ProgressDialog
from ui.video_packages import VideoSetup
from ui.video_page import VideoPage
from ui.widgets import SUGGESTED, note

try:
    from big_gnome_center_material import attach_window_material
except ImportError:
    attach_window_material = None

HOME = "home"
# The pages the Show all switch changes.
_DRIVER_PAGES = {"video", *(category.id for category in CATEGORIES)}

_logger = get_logger("Window")


def _controls(widget: Gtk.Widget) -> Iterator[Gtk.Widget]:
    """What the keyboard reaches in *widget*, each before what it holds."""
    child = widget.get_first_child()
    while child is not None:
        if child.get_mapped() and child.is_sensitive():
            if child.get_focusable() and not isinstance(child, Gtk.ScrolledWindow):
                yield child
            yield from _controls(child)
        child = child.get_next_sibling()


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application) -> None:
        super().__init__(application=application, title=APP_NAME)
        self.add_css_class("big-driver-manager")
        if attach_window_material is not None:
            self._window_material = attach_window_material(self, "big-driver-manager")
        # Narrower, the pages do not fit their widest translation.
        self.set_size_request(540, 480)

        # What the driver pages show, None until the first detection ends.
        self._found: Detection | None = None
        self._detecting = False
        self._detect_again = False
        self._ready_pages: set[str] = set()
        self._failed_pages: set[str] = set()
        # Packages asked for on the command line (driver notifications).
        self._pending_installs: list[str] = []
        # A refresh rebuilds the page, focused control included.
        self._refocus_page = False

        self.progress_dialog = ProgressDialog(self)
        self._home = HomePage(self.progress_dialog)
        self._installed = InstalledPage(self.progress_dialog)
        self._kernel = KernelPage(self.progress_dialog)
        self._video = VideoPage(self.progress_dialog)
        self._categories = {
            category.id: CategoryPage(self.progress_dialog, category)
            for category in CATEGORIES
        }

        self._page_action = self._add_actions()
        self._sidebar_buttons: dict[str, Gtk.ToggleButton] = {}
        self._pages = Gtk.Stack(
            transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=150
        )
        self._split_view = Adw.NavigationSplitView(
            min_sidebar_width=140,
            max_sidebar_width=220,
            sidebar=self._build_sidebar(),
            content=self._build_content(),
        )
        self.set_content(self._split_view)
        self._add_breakpoints()
        self._show_page(HOME)

        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_pressed)
        self.add_controller(keys)
        self.connect("notify::visible-dialog", self._on_visible_dialog_changed)
        self.connect("notify::focus-widget", self._queue_page_focus)
        GLib.idle_add(self._start_detection)

    def _add_actions(self) -> Gio.SimpleAction:
        """What the pages ask of the window (ui.base_page)."""
        for name, run in (
            ("refresh", self.refresh),
            ("detect-again", self._on_detect_again),
            ("recommend-restart", lambda: self._restart_banner.set_revealed(True)),
        ):
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda _action, _none, run=run: run())
            self.add_action(action)
        show_all = Gio.SimpleAction.new_stateful(
            "show-all", None, GLib.Variant("b", False)
        )
        show_all.connect("change-state", self._on_show_all)
        self.add_action(show_all)
        page = Gio.SimpleAction.new_stateful(
            "show-page", GLib.VariantType("s"), GLib.Variant("s", HOME)
        )
        page.connect("activate", lambda _action, name: self._show_page(name.unpack()))
        self.add_action(page)
        return page

    def _build_sidebar(self) -> Adw.NavigationPage:
        items = [
            (HOME, "go-home-symbolic", _("Home")),
            (
                "installed",
                "emblem-default-symbolic",
                pgettext("page name", "Installed"),
            ),
            ("kernel", "utilities-terminal-symbolic", _("Kernel")),
            ("video", "video-display-symbolic", _("Video")),
            *((category.id, category.icon, category.title) for category in CATEGORIES),
        ]
        sidebar = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=4,
            margin_start=8,
            margin_end=8,
            margin_top=8,
            margin_bottom=8,
        )
        sidebar.update_property([Gtk.AccessibleProperty.LABEL], [_("Categories")])
        for page, icon, title in items:
            content = Gtk.Box(spacing=8, margin_start=4, margin_end=4)
            content.append(Gtk.Image(icon_name=icon, pixel_size=18))
            content.append(Gtk.Label(label=title, xalign=0))
            button = Gtk.ToggleButton(
                child=content,
                tooltip_text=title,
                action_name="win.show-page",
                action_target=GLib.Variant("s", page),
                css_classes=("flat", "sidebar-button"),
            )
            button.update_property([Gtk.AccessibleProperty.LABEL], [title])
            self._sidebar_buttons[page] = button
            sidebar.append(button)
        toolbar = Adw.ToolbarView(
            content=Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER, child=sidebar
            )
        )
        toolbar.add_top_bar(Adw.HeaderBar())
        return Adw.NavigationPage(child=toolbar, title=APP_NAME)

    def _build_content(self) -> Adw.NavigationPage:
        for name, page in (
            (HOME, self._home),
            ("installed", self._installed),
            ("kernel", self._kernel),
            ("video", self._video),
            *self._categories.items(),
        ):
            page.set_margin_top(16)
            page.set_margin_bottom(24)
            width = 900 if name == HOME else 1200
            clamp = Adw.Clamp(
                maximum_size=width, tightening_threshold=width * 3 // 4, child=page
            )
            scrolled = Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER, child=clamp
            )
            self._pages.add_named(scrolled, name)

        # Replaces each page whose detection is running or failed.
        retry = Gtk.Button(
            label=_("Try Again"),
            halign=Gtk.Align.CENTER,
            action_name="win.detect-again",
            css_classes=("pill", SUGGESTED),
        )
        self._page_state = Gtk.Stack()
        self._page_state.add_named(self._pages, "ready")
        self._page_state.add_named(
            Adw.StatusPage(
                icon_name="dialog-error-symbolic",
                title=_("Detection Error"),
                description=_(
                    "Hardware detection failed. Check system logs for details."
                ),
                child=retry,
            ),
            "failed",
        )
        waiting = Adw.StatusPage(
            title=_("Checking your system…"),
            description=_("Detecting hardware and installed drivers."),
        )
        waiting.set_paintable(Adw.SpinnerPaintable.new(waiting))
        self._page_state.add_named(waiting, "waiting")

        self._restart_banner = Adw.Banner(
            title=_("A system reboot is recommended to apply changes."),
            button_label=_("Dismiss"),
        )
        self._restart_banner.connect(
            "button-clicked", lambda banner: banner.set_revealed(False)
        )
        toolbar = Adw.ToolbarView(content=self._page_state)
        toolbar.add_top_bar(self._build_content_header())
        toolbar.add_top_bar(self._restart_banner)
        return Adw.NavigationPage(child=toolbar, title=_("Content"))

    def _build_content_header(self) -> Adw.HeaderBar:
        self._show_all_label = note("", "caption")
        self._show_all_label.set_lines(2)
        self._show_all_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._show_all_label.set_hexpand(True)
        switch = Gtk.Switch(
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Show all drivers"),
            action_name="win.show-all",
        )
        switch.update_property([Gtk.AccessibleProperty.LABEL], [_("Show all drivers")])
        self._show_all_box = Gtk.Box(spacing=10, visible=False)
        self._show_all_box.append(self._show_all_label)
        self._show_all_box.append(switch)
        self._describe_show_all(False)

        menu = Gio.Menu()
        menu.append(_("About"), "app.about")
        menu_button = Gtk.MenuButton(
            icon_name="open-menu-symbolic", tooltip_text=_("Menu"), menu_model=menu
        )
        menu_button.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Application menu")]
        )
        header = Adw.HeaderBar(title_widget=self._show_all_box)
        header.pack_end(menu_button)
        return header

    def _add_breakpoints(self) -> None:
        """Narrow, the sidebar becomes a page of its own and the margins
        shrink."""
        for condition, margin in (("max-width: 700sp", 16), ("max-width: 500sp", 8)):
            breakpoint_ = Adw.Breakpoint.new(Adw.BreakpointCondition.parse(condition))
            # Only the last breakpoint that matches applies.
            breakpoint_.add_setter(self._split_view, "collapsed", True)
            for page in self._all_pages():
                breakpoint_.add_setter(page, "margin-start", margin)
                breakpoint_.add_setter(page, "margin-end", margin)
            self.add_breakpoint(breakpoint_)
        for page in self._all_pages():
            page.set_margin_start(32)
            page.set_margin_end(32)

    def _all_pages(self) -> list[Gtk.Widget]:
        return [
            self._home,
            self._installed,
            self._kernel,
            self._video,
            *self._categories.values(),
        ]

    # Navigation

    def open_page(self, page: str) -> None:
        """Show *page*, for ``--page PAGE``."""
        if page in self._sidebar_buttons:
            self._show_page(page)
        else:
            _logger.warning("Unknown page %s", page)

    def _show_page(self, page: str) -> None:
        # The person's choice also says where the focus goes.
        self._refocus_page = False
        self._page_action.set_state(GLib.Variant("s", page))
        self._pages.set_visible_child_name(page)
        self._show_page_state()
        self._split_view.set_show_content(True)
        if self._split_view.get_collapsed():
            self._page_state.child_focus(Gtk.DirectionType.TAB_FORWARD)
        else:
            self._sidebar_buttons[page].grab_focus()

    def _show_page_state(self) -> None:
        """The current page, or what replaces it until it has its answer."""
        page = self._pages.get_visible_child_name()
        if page in self._failed_pages:
            state = "failed"
        else:
            state = "ready" if page in self._ready_pages else "waiting"
        self._page_state.set_visible_child_name(state)
        self._show_all_box.set_visible(page in _DRIVER_PAGES and state == "ready")

    def _on_key_pressed(self, _controller, key: int, _code, _modifiers) -> bool:
        if key == Gdk.KEY_Escape:
            self._show_page(HOME)
            return True
        return False

    def _describe_show_all(self, show_all: bool) -> None:
        self._show_all_label.set_label(
            _("Showing all drivers, including incompatible ones")
            if show_all
            else _("Showing drivers detected as compatible with your computer")
        )

    def _on_show_all(self, action: Gio.SimpleAction, state: GLib.Variant) -> None:
        action.set_state(state)
        self._note_page_focus()
        self._describe_show_all(state.unpack())
        for page in (self._video, *self._categories.values()):
            page.set_show_all(state.unpack())
        self._queue_page_focus()

    # Detection

    def refresh(self) -> None:
        """Read everything again, asked for by the page shown."""
        self._refocus_page = True
        GLib.idle_add(self._start_detection)

    def _on_detect_again(self) -> None:
        self._ready_pages.clear()
        self._failed_pages.clear()
        self._show_page_state()
        self.refresh()

    def _start_detection(self) -> bool:
        if self._detecting:
            self._detect_again = True
        else:
            self._detecting = True
            threading.Thread(target=self._detect, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _detect(self) -> None:
        try:
            found = detect()
        except Exception:
            _logger.exception("Hardware detection failed")
            GLib.idle_add(self._finish_detection, set(self._sidebar_buttons))
        else:
            GLib.idle_add(self._fill_first_pages, found)
            # For the next detection: no page waits for the network.
            lts_kernels.refresh()

    def _fill_first_pages(self, found: Detection) -> bool:
        """Home, kernel and video; the driver pages, slower to build, follow
        once the window has drawn these."""
        setup = VideoSetup.of(found.cards, found.installed, found.offered)
        filled = self._fill(
            {
                HOME: lambda: self._home.show_found(found, setup),
                "kernel": lambda: self._kernel.show_found(
                    found.kernels, found.running_kernel, found.repository_errors
                ),
                "video": lambda: self._video.show_found(
                    found.cards, found.video_drivers, setup
                ),
            },
            found.failed_pages,
        )
        if filled:
            GLib.idle_add(self._fill_driver_pages, found)
        return GLib.SOURCE_REMOVE

    def _fill_driver_pages(self, found: Detection) -> bool:
        self._found = found
        entries = found.database.entries()
        filled = self._fill(
            {
                category: lambda page=page, category=category: page.show_found(
                    [entry for entry in entries if entry.category == category]
                )
                for category, page in self._categories.items()
            }
            | {
                "installed": lambda: self._installed.show_found(
                    entries=entries,
                    kernels=[k for k in found.kernels if k["installed"]],
                    running_kernel=found.running_kernel,
                    video_drivers=found.video_drivers,
                    mesa_variant=found.mesa_variant,
                )
            },
            found.failed_pages,
        )
        if not filled:
            return GLib.SOURCE_REMOVE
        self._categories["ethernet"].show_links(found.wired_links)
        self._finish_detection(found.failed_pages)
        self._handle_pending_install()
        self._categories["printer"].set_searching_network(True)
        threading.Thread(
            target=self._find_network_printers, args=(found,), daemon=True
        ).start()
        return GLib.SOURCE_REMOVE

    def _fill(self, pages: dict[str, Callable[[], None]], failed: set[str]) -> bool:
        """Show in each page what was found for it. An error in one ends the
        detection as failed: what the others show may be wrong too."""
        self._note_page_focus()
        try:
            for page, show in pages.items():
                if page not in failed:
                    show()
        except Exception:
            _logger.exception("Showing the detection results failed")
            self._finish_detection(set(self._sidebar_buttons))
            return False
        self._ready_pages |= pages.keys()
        self._show_page_state()
        return True

    def _finish_detection(self, failed_pages: set[str]) -> bool:
        """Put the error in place of *failed_pages*."""
        self._note_page_focus()
        self._failed_pages = set(failed_pages)
        self._show_page_state()
        self._detecting = False
        self._queue_page_focus()
        if self._detect_again:
            self._detect_again = False
            self._start_detection()
        return GLib.SOURCE_REMOVE

    def _find_network_printers(self, found: Detection) -> None:
        printers: list[NetworkPrinter] = []
        try:
            printers = detect_network_printers()
        finally:
            GLib.idle_add(self._show_network_printers, found, printers)

    def _show_network_printers(
        self, found: Detection, printers: list[NetworkPrinter]
    ) -> bool:
        # A refresh may have started a search of its own meanwhile.
        if found is self._found:
            page = self._categories["printer"]
            page.set_searching_network(False)
            if match_network_printers(found.database, printers):
                self._note_page_focus()
                page.show_found(found.database.printers)
                self._queue_page_focus()
        return GLib.SOURCE_REMOVE

    # Keyboard focus across a refresh

    def focus_lost(self) -> bool:
        """The focused control went away or insensitive: GTK then moves the
        focus to the sidebar's first button or the page's scrolled area, or in
        an inactive window, such as behind Pamac's, leaves it on the removed
        control. Anywhere else the person put it."""
        focus = self.get_focus()
        return (
            focus is None
            or focus.get_root() is None
            or focus is self._sidebar_buttons[HOME]
            or isinstance(focus, Gtk.ScrolledWindow)
        )

    def _note_page_focus(self) -> None:
        focus = self.get_focus()
        if focus is not None and focus.is_ancestor(self._page_state):
            self._refocus_page = True

    def _queue_page_focus(self, *_args) -> None:
        def on_frame(*_args) -> bool:
            GLib.idle_add(self._restore_page_focus)
            return GLib.SOURCE_REMOVE

        def wait_for_layout() -> bool:
            self.add_tick_callback(on_frame)
            return GLib.SOURCE_REMOVE

        if self._refocus_page:
            # After the last batch of rows and the layout that gives them a place.
            GLib.idle_add(wait_for_layout, priority=GLib.PRIORITY_LOW)

    def _restore_page_focus(self) -> bool:
        """Put the focus a refresh took from the page on a control in view,
        once no dialog holds it: a closed one does until its animation ends."""
        focus = self.get_focus()
        in_dialog = self.get_visible_dialog() is not None or (
            focus is not None and focus.get_ancestor(Adw.Dialog) is not None
        )
        if not self._refocus_page or self._detecting or in_dialog:
            return GLib.SOURCE_REMOVE
        self._refocus_page = False
        if self.focus_lost():
            page = self._pages.get_visible_child_name()
            control = self._sidebar_buttons[page]
            for control in _controls(self._page_state):
                _placed, bounds = control.compute_bounds(self._page_state)
                if bounds.get_y() >= 0:
                    break
            control.grab_focus()
        return GLib.SOURCE_REMOVE

    # Installations asked for on the command line

    def request_install(self, package: str) -> None:
        """Open the page holding *package* and ask to install it, for
        ``--install PACKAGE``. While detection runs or a dialog is open the
        request waits, behind any earlier one."""
        if package not in self._pending_installs:
            self._pending_installs.append(package)
        if self._found is not None:
            self._handle_pending_install()
            # The device may have been plugged in after the last detection.
            self.refresh()

    def _on_visible_dialog_changed(self, *_args) -> None:
        # A confirmation closes before its response handler opens the
        # progress dialog: look again once that handler has run.
        if self._found is not None:
            GLib.idle_add(self._handle_pending_install)

    def _handle_pending_install(self) -> bool:
        # A plan ends in a dialog (its confirmation or its error), whose
        # closing brings the request back.
        if (
            not self._pending_installs
            or self.get_visible_dialog() is not None
            or self._video.planning()
            or self._kernel.planning()
        ):
            return GLib.SOURCE_REMOVE
        package = self._pending_installs.pop(0)
        for category, page in self._categories.items():
            item = page.find_item(package)
            if item is not None:
                self._show_page(category)
                page.prompt_install(item)
                return GLib.SOURCE_REMOVE
        _logger.warning("Requested package %s not found in database", package)
        present_message(
            self,
            _("Install Driver"),
            _("Hardware detection failed. Check system logs for details.")
            if self._failed_pages
            else _("{} is not among the drivers this program offers.").format(package),
        )
        return GLib.SOURCE_REMOVE
