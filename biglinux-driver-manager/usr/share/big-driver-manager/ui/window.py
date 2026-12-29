"""
Big Driver Manager - Main Window

Sidebar navigation using Adw.NavigationSplitView:
  Sidebar categories → Content pages (Stack)
"""

import threading
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core import nvidia_branches
from core.constants import APP_NAME
from core.logging_config import get_logger
from core.network_printers import (
    NetworkPrinter,
    detect_network_printers,
    match_network_printers,
)
from gi.repository import Adw, Gdk, Gio, GLib, Gtk, Pango
from utils.i18n import _, ngettext
from utils.ui_constants import (
    WINDOW_DEFAULT_HEIGHT,
    WINDOW_DEFAULT_WIDTH,
    WINDOW_MIN_HEIGHT,
    WINDOW_MIN_WIDTH,
)

from ui.base_page import present_message
from ui.category_page import CategorySection
from ui.detection import Detection, detect
from ui.home_page import HomePage
from ui.installed_page import InstalledPage
from ui.kernel_page import KernelSection
from ui.mesa_data import _get_recommendations, _intel_generations
from ui.mesa_page import MesaSection
from ui.progress_dialog import ProgressDialog

try:
    from big_gnome_center_material import attach_window_material
except ImportError:
    attach_window_material = None

# Warn before installing when the package database is older than this
_STALE_SYNC_DAYS = 14

# Category definitions: (id, icon, title, description)
_CATEGORY_DEFS = [
    (
        "video",
        "video-display-symbolic",
        _("Video / GPU"),
        _("Mesa, NVIDIA, and GPU drivers."),
    ),
    (
        "wifi",
        "network-wireless-symbolic",
        _("Wi-Fi"),
        _("Wireless network adapter drivers."),
    ),
    (
        "ethernet",
        "network-wired-symbolic",
        _("Ethernet"),
        _("Wired network adapter drivers."),
    ),
    (
        "bluetooth",
        "bluetooth-symbolic",
        _("Bluetooth"),
        _("Bluetooth adapter drivers."),
    ),
    (
        "dvb",
        "tv-symbolic",
        _("DVB / TV"),
        _("Digital TV tuner firmware."),
    ),
    (
        "sound",
        "audio-speakers-symbolic",
        _("Audio"),
        _("Audio device firmware."),
    ),
    (
        "webcam",
        "camera-web-symbolic",
        _("Webcam"),
        _("Webcam drivers and firmware."),
    ),
    (
        "touchscreen",
        "input-touchpad-symbolic",
        _("Touchscreen"),
        _("Touchscreen device firmware."),
    ),
    (
        "printer",
        "printer-symbolic",
        _("Printers"),
        _("Printer drivers and support packages."),
    ),
    (
        "printer3d",
        "printer-symbolic",
        _("3D Printers"),
        _("3D printer firmware."),
    ),
    (
        "scanner",
        "scanner-symbolic",
        _("Scanners"),
        _("Scanner drivers and SANE backends."),
    ),
    (
        "other",
        "application-x-firmware-symbolic",
        _("Other"),
        _("Additional drivers and firmware."),
    ),
]


class KernelManagerWindow(Adw.ApplicationWindow):
    """Main window with sidebar navigation."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.add_css_class("big-driver-manager")
        if attach_window_material is not None:
            self._window_material = attach_window_material(self, "big-driver-manager")
        self._logger = get_logger("Window")
        self._detection_in_progress = False
        self._refresh_pending = False
        self.set_title(APP_NAME)
        self.set_default_size(WINDOW_DEFAULT_WIDTH, WINDOW_DEFAULT_HEIGHT)
        # Collapsed, the widest page needs 524 px (measured with pt_BR text).
        self.set_size_request(WINDOW_MIN_WIDTH, WINDOW_MIN_HEIGHT)
        self.set_resizable(True)
        self._category_sections: dict[str, CategorySection] = {}
        # Packages requested from the command line (driver notifications),
        # handled in order once the category pages are populated.
        self._pending_installs: list[str] = []
        # What the driver pages show, None until the first detection ends.
        self._found: Detection | None = None
        self._failed_pages: set[str] = set()
        self._sidebar_buttons: dict[str, Gtk.ToggleButton] = {}
        self._sidebar_syncing = False
        # A refresh rebuilds the page, focused control included.
        self._refocus_page = False
        self._build_ui()
        GLib.idle_add(self._start_detection)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        sidebar_page = self._build_sidebar()
        content_page = self._build_content_stack()

        # === SPLIT VIEW ===
        self._split_view = Adw.NavigationSplitView()
        self._split_view.set_min_sidebar_width(140)
        self._split_view.set_max_sidebar_width(220)
        self._split_view.set_sidebar(sidebar_page)
        self._split_view.set_content(content_page)

        # Responsive breakpoints
        all_sections = [
            self._installed_page,
            self.mesa_section,
            self.kernel_section,
        ] + list(self._category_sections.values())
        self._setup_breakpoints(all_sections)

        # Progress dialog
        self.progress_dialog = ProgressDialog(self)
        self.connect("notify::visible-dialog", self._on_visible_dialog_changed)
        self.connect("notify::focus-widget", self._queue_page_focus)
        self._installed_page.set_progress_dialog(self.progress_dialog)
        self.mesa_section.set_progress_dialog(self.progress_dialog)
        self.kernel_section.set_progress_dialog(self.progress_dialog)
        self._installed_page.set_refresh_handler(self.refresh_data_async)
        self.mesa_section.set_refresh_handler(self.refresh_data_async)
        self.kernel_section.set_refresh_handler(self.refresh_data_async)
        for sec in self._category_sections.values():
            sec.set_progress_dialog(self.progress_dialog)
            sec.set_refresh_handler(self.refresh_data_async)
        self._home.set_progress_dialog(self.progress_dialog)

        # Initial state — select Home
        self._select_sidebar_page("welcome")

        self.set_content(self._split_view)

        # Escape key goes home
        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

    def _build_sidebar(self) -> Adw.NavigationPage:
        """Build the navigation sidebar."""
        sidebar_toolbar = Adw.ToolbarView()

        sidebar_header = Adw.HeaderBar()
        sidebar_title = Adw.WindowTitle.new(APP_NAME, "")
        sidebar_header.set_title_widget(sidebar_title)
        sidebar_toolbar.add_top_bar(sidebar_header)

        sidebar_scroll = Gtk.ScrolledWindow()
        sidebar_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sidebar_scroll.set_vexpand(True)

        self._sidebar_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self._sidebar_box.add_css_class("sidebar-nav")
        self._sidebar_box.set_margin_start(8)
        self._sidebar_box.set_margin_end(8)
        self._sidebar_box.set_margin_top(8)
        self._sidebar_box.set_margin_bottom(8)
        self._sidebar_box.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Categories")]
        )

        _SIDEBAR_ITEMS = [
            ("welcome", "go-home-symbolic", _("Home")),
            ("installed", "emblem-default-symbolic", _("Installed")),
            ("kernel", "utilities-terminal-symbolic", _("Kernel")),
            ("video", "video-display-symbolic", _("Video")),
        ] + [
            (cat_id, icon, title)
            for cat_id, icon, title, _desc in _CATEGORY_DEFS
            if cat_id != "video"
        ]

        for page_id, icon_name, label_text in _SIDEBAR_ITEMS:
            btn = Gtk.ToggleButton()
            btn.set_name(page_id)
            btn.add_css_class("flat")
            btn.add_css_class("sidebar-nav-btn")
            btn.set_halign(Gtk.Align.FILL)
            btn.set_hexpand(True)
            btn.set_tooltip_text(label_text)
            btn.update_property([Gtk.AccessibleProperty.LABEL], [label_text])
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_margin_start(4)
            box.set_margin_end(4)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            icon = Gtk.Image.new_from_icon_name(icon_name)
            icon.set_pixel_size(18)
            box.append(icon)
            lbl = Gtk.Label(label=label_text)
            lbl.set_halign(Gtk.Align.START)
            lbl.set_hexpand(True)
            box.append(lbl)
            btn.set_child(box)
            btn.connect("toggled", self._on_sidebar_button_toggled, page_id)
            self._sidebar_buttons[page_id] = btn
            self._sidebar_box.append(btn)

        sidebar_scroll.set_child(self._sidebar_box)
        sidebar_toolbar.set_content(sidebar_scroll)
        return Adw.NavigationPage.new(sidebar_toolbar, _("Categories"))

    def _build_content_stack(self) -> Adw.NavigationPage:
        """Build the content area with all pages in a stack."""
        content_toolbar = Adw.ToolbarView()
        content_toolbar.set_top_bar_style(Adw.ToolbarStyle.FLAT)

        self._content_header = self._create_content_header()
        content_toolbar.add_top_bar(self._content_header)

        self._reboot_banner = Adw.Banner()
        self._reboot_banner.set_title(
            _("A system reboot is recommended to apply changes.")
        )
        self._reboot_banner.set_button_label(_("Dismiss"))
        self._reboot_banner.connect(
            "button-clicked", lambda banner: banner.set_revealed(False)
        )
        self._reboot_banner.set_revealed(False)
        content_toolbar.add_top_bar(self._reboot_banner)

        self._stack = Gtk.Stack()
        self._stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self._stack.set_transition_duration(150)

        self._home = HomePage(
            on_navigate=self._navigate_to, on_refresh=self.refresh_data_async
        )
        self._stack.add_titled(
            self._wrap_scroll(self._home, clamp=900), "welcome", _("Home")
        )

        self._installed_page = InstalledPage()
        self._stack.add_titled(
            self._wrap_scroll(self._installed_page, clamp=1200, margin=32),
            "installed",
            _("Installed"),
        )

        self.kernel_section = KernelSection()
        self._stack.add_titled(
            self._wrap_scroll(self.kernel_section, clamp=1200, margin=32),
            "kernel",
            _("Kernel"),
        )

        self.mesa_section = MesaSection()
        self._stack.add_titled(
            self._wrap_scroll(self.mesa_section, clamp=1200, margin=32),
            "video",
            _("Video"),
        )

        for cat_id, icon_name, cat_title, cat_desc in _CATEGORY_DEFS:
            if cat_id == "video":
                continue
            section = CategorySection(
                title=cat_title,
                description=cat_desc,
                icon_name=icon_name,
                category_id=cat_id,
            )
            self._stack.add_titled(
                self._wrap_scroll(section, clamp=1200, margin=32), cat_id, cat_title
            )
            self._category_sections[cat_id] = section

        # Replaces each page whose detection failed.
        failed_page = Adw.StatusPage()
        failed_page.set_icon_name("dialog-error-symbolic")
        failed_page.set_title(_("Detection Error"))
        failed_page.set_description(
            _("Hardware detection failed. Check system logs for details.")
        )
        retry_btn = Gtk.Button(label=_("Try Again"))
        retry_btn.add_css_class("pill")
        retry_btn.add_css_class("suggested-action")
        retry_btn.set_halign(Gtk.Align.CENTER)
        retry_btn.connect("clicked", self._on_retry_detection)
        failed_page.set_child(retry_btn)

        self._content_state = Gtk.Stack()
        self._content_state.add_named(self._stack, "pages")
        self._content_state.add_named(failed_page, "failed")
        self._content_state.set_visible_child_name("pages")
        content_toolbar.set_content(self._content_state)
        return Adw.NavigationPage.new(content_toolbar, _("Content"))

    def _setup_breakpoints(self, sections: list) -> None:
        """Configure responsive breakpoints for content sections."""
        bp1 = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 700sp"))
        bp1.add_setter(self._split_view, "collapsed", True)
        for sec in sections:
            bp1.add_setter(sec, "margin-start", 16)
            bp1.add_setter(sec, "margin-end", 16)
        self.add_breakpoint(bp1)

        # Only the last matching breakpoint applies: it repeats the collapse.
        bp2 = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 500sp"))
        bp2.add_setter(self._split_view, "collapsed", True)
        for sec in sections:
            bp2.add_setter(sec, "margin-start", 8)
            bp2.add_setter(sec, "margin-end", 8)
        self.add_breakpoint(bp2)

    @staticmethod
    def _wrap_scroll(
        child: Gtk.Widget, clamp: int = 0, margin: int = 0
    ) -> Gtk.ScrolledWindow:
        """Wrap a widget in ScrolledWindow with optional Clamp and margins."""
        if margin:
            child.set_margin_start(margin)
            child.set_margin_end(margin)
            child.set_margin_top(16)
            child.set_margin_bottom(24)

        target = child
        if clamp:
            clamped = Adw.Clamp(
                maximum_size=clamp, tightening_threshold=int(clamp * 0.75)
            )
            clamped.set_child(child)
            target = clamped

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(target)
        return scroll

    def _create_content_header(self) -> Adw.HeaderBar:
        header = Adw.HeaderBar()
        header.set_show_title(True)

        # Centered title widget with description + switch
        center_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        center_box.set_halign(Gtk.Align.FILL)
        center_box.set_valign(Gtk.Align.CENTER)
        center_box.set_hexpand(True)

        self._show_all_label = Gtk.Label()
        self._show_all_label.set_label(
            _("Showing drivers detected as compatible with your computer")
        )
        self._show_all_label.add_css_class("dim-label")
        self._show_all_label.add_css_class("caption")
        self._show_all_label.set_ellipsize(Pango.EllipsizeMode.END)
        self._show_all_label.set_hexpand(True)
        center_box.append(self._show_all_label)

        self._show_all_switch = Gtk.Switch()
        self._show_all_switch.set_valign(Gtk.Align.CENTER)
        self._show_all_switch.set_tooltip_text(_("Show all drivers"))
        self._show_all_switch.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Show all drivers")]
        )
        self._show_all_switch.connect("notify::active", self._on_show_all_toggled)
        center_box.append(self._show_all_switch)

        self._show_all_box = center_box
        self._show_all_box.set_visible(False)
        header.set_title_widget(self._show_all_box)

        # Menu (rightmost)
        menu_btn = Gtk.MenuButton()
        menu_btn.set_icon_name("open-menu-symbolic")
        menu_btn.set_tooltip_text(_("Menu"))
        menu_btn.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Application menu")]
        )
        menu = Gio.Menu()
        menu.append(_("About"), "app.about")
        menu_btn.set_menu_model(menu)
        header.pack_end(menu_btn)

        self._setup_actions()
        return header

    # ------------------------------------------------------------------
    # Navigation
    # ------------------------------------------------------------------

    # Pages where the show-all toggle is relevant
    _DRIVER_PAGES = {"video"} | {
        cat_id for cat_id, *_ in _CATEGORY_DEFS if cat_id != "video"
    }

    def _on_sidebar_button_toggled(
        self, button: Gtk.ToggleButton, page_id: str
    ) -> None:
        if self._sidebar_syncing:
            return
        if not button.get_active():
            if self._stack.get_visible_child_name() == page_id:
                self._select_sidebar_page(page_id)
            return
        self._select_sidebar_page(page_id)

    def _select_sidebar_page(self, page_id: str) -> None:
        # The person's choice also says where the focus goes.
        self._refocus_page = False
        self._sidebar_syncing = True
        try:
            for current_page, button in self._sidebar_buttons.items():
                button.set_active(current_page == page_id)
            self._stack.set_visible_child_name(page_id)
            self._show_page_state()
            # On collapsed split view, show content pane
            self._split_view.set_show_content(True)
        finally:
            self._sidebar_syncing = False

    def _show_page_state(self) -> None:
        """The current page, or the error that replaces it."""
        page = self._stack.get_visible_child_name()
        failed = page in self._failed_pages
        self._content_state.set_visible_child_name("failed" if failed else "pages")
        self._show_all_box.set_visible(page in self._DRIVER_PAGES and not failed)

    def _navigate_to(self, page_name: str) -> None:
        """Navigate to a page (used by home page action rows)."""
        self._select_sidebar_page(page_name)
        self._sidebar_buttons[page_name].grab_focus()

    def _on_key_pressed(self, _ctrl, keyval, _keycode, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self._select_sidebar_page("welcome")
            return True
        return False

    # ------------------------------------------------------------------
    # Hardware detection (background thread)
    # ------------------------------------------------------------------

    def _start_detection(self) -> bool:
        if self._detection_in_progress:
            self._refresh_pending = True
        else:
            self._detection_in_progress = True
            threading.Thread(target=self._detect, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def _detect(self) -> None:
        try:
            found = detect()
        except Exception:
            self._logger.exception("Hardware detection failed")
            GLib.idle_add(self._show_detection_failed)
        else:
            GLib.idle_add(self._show_found, found)

    def _show_found(self, found: Detection) -> bool:
        """Home, kernel and video; the driver pages, slower to build, follow
        once the window has drawn these."""
        if self._fill_pages(self._fill_first_pages, found):
            GLib.idle_add(self._show_driver_pages, found)
        return GLib.SOURCE_REMOVE

    def _show_driver_pages(self, found: Detection) -> bool:
        if self._fill_pages(self._fill_driver_pages, found):
            self._finish_detection(found.failed_pages)
        return GLib.SOURCE_REMOVE

    def _fill_pages(self, fill: Callable[[Detection], None], found: Detection) -> bool:
        self._note_page_focus()
        try:
            fill(found)
        except Exception:
            self._logger.exception("Showing the detection results failed")
            self._show_detection_failed()
            return False
        return True

    def _show_detection_failed(self) -> bool:
        self._note_page_focus()
        self._finish_detection(set(self._sidebar_buttons))
        return GLib.SOURCE_REMOVE

    def _finish_detection(self, failed_pages: set[str]) -> None:
        """Put the error in place of *failed_pages*."""
        self._failed_pages = failed_pages
        self._show_page_state()
        self._detection_in_progress = False
        self._queue_page_focus()
        if self._refresh_pending:
            self._refresh_pending = False
            self._start_detection()

    def refresh_data_async(self) -> None:
        """Queue a full data refresh, asked for by the page shown."""
        self._refocus_page = True
        GLib.idle_add(self._start_detection)

    def _focus_in_page(self) -> bool:
        focus = self.get_focus()
        return focus is not None and focus.is_ancestor(self._content_state)

    def focus_lost(self) -> bool:
        """The focused control went away or insensitive: GTK then moves the
        focus to the sidebar's first button or the page's scrolled area.
        Anywhere else the person put it."""
        focus = self.get_focus()
        return (
            focus is None
            or focus is self._sidebar_buttons["welcome"]
            or isinstance(focus, Gtk.ScrolledWindow)
        )

    def _note_page_focus(self) -> None:
        self._refocus_page = self._refocus_page or self._focus_in_page()

    def _queue_page_focus(self, *_args) -> None:
        if self._refocus_page:
            # After the layout: the page's new controls have no place before it.
            GLib.idle_add(self._restore_page_focus, priority=GLib.PRIORITY_LOW)

    def _restore_page_focus(self) -> bool:
        """Put the focus a refresh took from the page back in it, once no
        dialog holds it: a closed one does until its animation ends."""
        focus = self.get_focus()
        in_dialog = self.get_visible_dialog() is not None or (
            focus is not None and focus.get_ancestor(Adw.Dialog) is not None
        )
        if not self._refocus_page or self._detection_in_progress or in_dialog:
            return GLib.SOURCE_REMOVE
        self._refocus_page = False
        if self.focus_lost() and not self._content_state.child_focus(
            Gtk.DirectionType.TAB_FORWARD
        ):
            page = self._stack.get_visible_child_name()
            self._sidebar_buttons[page].grab_focus()
        return GLib.SOURCE_REMOVE

    def _on_retry_detection(self, *_args) -> None:
        self._failed_pages = set()
        self._home.show_checking()
        self._select_sidebar_page(self._stack.get_visible_child_name() or "welcome")
        self.refresh_data_async()

    def _fill_first_pages(self, found: Detection) -> None:
        self._fill_home(found)
        if "kernel" not in found.failed_pages:
            self.kernel_section.set_preloaded_data(
                found.kernels, found.running_kernel, found.repository_errors
            )
        if "video" not in found.failed_pages:
            self.mesa_section.set_preloaded_data(
                found.mesa_variants,
                found.cards,
                found.video_drivers,
                found.installed,
                found.offered,
            )

    def _fill_driver_pages(self, found: Detection) -> None:
        self._found = found
        entries = found.database.entries()
        for page, section in self._category_sections.items():
            section.set_items([entry for entry in entries if entry.category == page])
        self._category_sections["ethernet"].set_link_status(found.wired_links)
        self._handle_pending_install()
        if "installed" not in found.failed_pages:
            self._installed_page.set_installed_data(
                entries=entries,
                kernels=[k for k in found.kernels if k["installed"]],
                running_kernel=found.running_kernel,
                video_drivers=found.video_drivers,
                mesa_variants=found.mesa_variants,
            )
        self._category_sections["printer"].show_network_scan()
        threading.Thread(
            target=self._find_network_printers, args=(found,), daemon=True
        ).start()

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
            section = self._category_sections["printer"]
            section.hide_network_scan()
            if match_network_printers(found.database, printers):
                section.set_items(found.database.printers)
        return GLib.SOURCE_REMOVE

    def _fill_home(self, found: Detection) -> None:
        """This boot's problems, the drivers worth installing and the alerts."""
        home = self._home
        home.clear_alerts()
        if found.failed_pages:
            home.add_alert(
                _("Hardware detection failed. Check system logs for details."),
                action_label=_("Try Again"),
                on_action=self._on_retry_detection,
            )

        missing, installed = _get_recommendations(
            {card.vendor for card in found.cards},
            found.installed,
            next(v["id"] for v in found.mesa_variants if v["active"]),
            nvidia_branches.installed_branch(found.installed) is not None,
            intel_gens=_intel_generations(found.cards),
            offered=found.offered,
        )
        home.set_video_recommendations(
            missing,
            installed,
            ", ".join(sorted({card.brand for card in found.cards if card.brand})),
        )
        home.set_driver_suggestions(
            [m for m in found.database.modules if m.detected and not m.installed]
        )
        home.show_video_problem(found.video_problem)
        for kernel in found.kernels:
            if kernel.get("obsolete"):
                home.add_alert(
                    _(
                        "Obsolete kernel: {} — no longer receives security updates"
                    ).format(kernel["name"]),
                    alert_type="warning",
                    action_label=_("Manage"),
                    action_page="kernel",
                )
        if found.sync_age_days is not None and found.sync_age_days >= _STALE_SYNC_DAYS:
            days = int(found.sync_age_days)
            home.add_alert(
                ngettext(
                    "The package database was last updated {} day ago. "
                    "Update your system before installing drivers to avoid "
                    "download failures and missing packages.",
                    "The package database was last updated {} days ago. "
                    "Update your system before installing drivers to avoid "
                    "download failures and missing packages.",
                    days,
                ).format(days),
                alert_type="info",
            )
        home.update_banner()

    # ------------------------------------------------------------------
    # Install request from the command line (driver notifications)
    # ------------------------------------------------------------------

    def open_page(self, page_id: str) -> None:
        """Show the sidebar page *page_id*, for ``--page PAGE``."""
        if page_id not in self._sidebar_buttons:
            self._logger.warning("Unknown page %s", page_id)
            return
        self._navigate_to(page_id)

    def request_install(self, package: str) -> None:
        """Open the page holding *package* and ask to install it.

        Called by the application for ``--install PACKAGE``; while detection
        runs or a dialog is open (a confirmation, an operation and its
        result), the request waits for it behind any earlier one.
        """
        if package not in self._pending_installs:
            self._pending_installs.append(package)
        if self._found is not None:
            self._handle_pending_install()
            # The device may have been plugged in after the last detection.
            self.refresh_data_async()

    def _on_visible_dialog_changed(self, *_args) -> None:
        # A confirmation closes before its response handler opens the
        # progress dialog: look again once that handler has run.
        if self._found is not None:
            GLib.idle_add(self._handle_pending_install)

    def _handle_pending_install(self) -> None:
        # A plan ends in a dialog (its confirmation or its error), whose
        # closing brings the request back.
        planning = self.mesa_section.planning() or self.kernel_section.planning()
        if self.get_visible_dialog() is not None or planning:
            return
        if not self._pending_installs:
            return
        package = self._pending_installs.pop(0)
        for cat_id, section in self._category_sections.items():
            item = section.find_item(package)
            if item is not None:
                self._navigate_to(cat_id)
                section.prompt_install(item)
                return
        self._logger.warning("Requested package %s not found in database", package)
        present_message(
            self,
            _("Install Driver"),
            _("Hardware detection failed. Check system logs for details.")
            if self._failed_pages
            else _("{} is not among the drivers this program offers.").format(package),
        )

    # ------------------------------------------------------------------
    # Reboot banner
    # ------------------------------------------------------------------

    def show_reboot_banner(self) -> None:
        """Reveal the reboot-recommended banner until it is dismissed."""
        self._reboot_banner.set_revealed(True)

    # ------------------------------------------------------------------
    # Show-all toggle
    # ------------------------------------------------------------------

    def _on_show_all_toggled(self, switch: Gtk.Switch, _pspec: object) -> None:
        show_all = switch.get_active()
        if show_all:
            self._show_all_label.set_label(
                _("Showing all drivers, including incompatible ones")
            )
        else:
            self._show_all_label.set_label(
                _("Showing drivers detected as compatible with your computer")
            )
        self.mesa_section.set_show_all(show_all)
        for sec in self._category_sections.values():
            sec.set_show_all(show_all)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _setup_actions(self) -> None:
        about_action = Gio.SimpleAction.new("about", None)
        about_action.connect("activate", self._on_about_activated)
        self.get_application().add_action(about_action)

    def _on_about_activated(self, _action, _param) -> None:
        from core.constants import APP_AUTHOR, APP_VERSION, APP_WEBSITE

        about = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon="big-driver-manager",
            version=APP_VERSION,
            developer_name=APP_AUTHOR,
            website=APP_WEBSITE,
            issue_url="https://github.com/biglinux/biglinux-driver-manager/issues",
            copyright="© 2024-2025 BigLinux Team",
            license_type=Gtk.License.GPL_3_0,
            developers=[APP_AUTHOR],
            artists=[APP_AUTHOR],
        )
        about.present(self)
