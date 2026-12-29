"""
Big Driver Manager - Base Section

Shared functionality for UI sections (Kernel, Mesa):
progress handling, dialogs, badges and loading spinner.
"""

import threading
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.driver_database import DriverEntry, PeripheralEntry
from core.driver_installer import DriverInstaller
from core.secureboot import secure_boot_enabled
from gi.repository import Adw, GLib, Gtk
from utils.i18n import _

AUR_NOTICE = _(
    "This package is not in the official repositories. It will be built "
    "from the AUR on your computer, which can take several minutes and is "
    "not reviewed by the distribution."
)


def create_badge(text: str, style_class: str) -> Gtk.Box:
    """Create a colored pill badge (badge-box + color class)."""
    badge = Gtk.Label.new(text)
    badge.add_css_class("caption")
    badge.add_css_class("badge")

    box = Gtk.Box()
    box.add_css_class(style_class)
    box.add_css_class("badge-box")
    box.set_valign(Gtk.Align.CENTER)
    box.update_property([Gtk.AccessibleProperty.LABEL], [text])
    box.append(badge)
    return box


def package_row(
    icon: Gtk.Image,
    title: str | Gtk.Widget,
    subtitle: str = "",
    *,
    compact: bool = False,
) -> Gtk.Box:
    """A row naming a package or device beside its icon; the caller appends
    the badges and buttons that end it."""
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8 if compact else 10)
    row.set_valign(Gtk.Align.CENTER)
    row.add_css_class("purpose-pkg-row")
    row.append(icon)

    text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1 if compact else 2)
    text.set_hexpand(True)
    text.append(Gtk.Label(label=title, xalign=0) if isinstance(title, str) else title)
    if subtitle:
        label = Gtk.Label(label=subtitle, xalign=0, wrap=True)
        label.add_css_class("dim-label")
        label.add_css_class("caption")
        text.append(label)
    row.append(text)
    return row


def needs_reboot(item: DriverEntry) -> bool:
    """A kernel module or firmware takes effect on the next boot; a printer
    or scanner driver at once."""
    return not isinstance(item, PeripheralEntry)


def present_message(parent: Gtk.Widget | None, heading: str, body: str) -> None:
    """Tell the person something that needs no decision."""
    dialog = Adw.AlertDialog()  # noqa: TID251 - owner
    dialog.set_heading(heading)
    dialog.set_body(body)
    dialog.add_response("ok", _("OK"))
    dialog.set_default_response("ok")
    dialog.set_close_response("ok")
    dialog.present(parent)


def present_confirmation(
    parent: Gtk.Widget | None,
    heading: str,
    body: str,
    action: str,
    on_confirm: Callable[[], None],
    *,
    destructive: bool = False,
    use_markup: bool = False,
    extra_child: Gtk.Widget | None = None,
) -> None:
    """Ask before *action*, a button's label: *on_confirm* runs only when it is
    chosen. Cancel is the default, and what closing the dialog means."""
    dialog = Adw.AlertDialog()  # noqa: TID251 - owner
    dialog.set_heading(heading)
    dialog.set_body_use_markup(use_markup)
    dialog.set_body(body)
    dialog.set_extra_child(extra_child)
    dialog.add_response("cancel", _("Cancel"))
    dialog.add_response("confirm", action)
    dialog.set_response_appearance(
        "confirm",
        Adw.ResponseAppearance.DESTRUCTIVE
        if destructive
        else Adw.ResponseAppearance.SUGGESTED,
    )
    dialog.set_default_response("cancel")
    dialog.set_close_response("cancel")
    dialog.connect("response::confirm", lambda *_args: on_confirm())
    dialog.present(parent)


SECURE_BOOT_NOTICE = _(
    "Secure Boot is on and blocks drivers compiled on this computer: "
    "this driver will only work with Secure Boot turned off."
)


def install_confirm_body(
    package: str, in_repo: bool | None, kernel_driver: str = ""
) -> str:
    """Body text for the install confirmation dialog.

    *kernel_driver* is the built-in driver already running the device, if any.
    """
    body = _("Install {}?").format(package)
    if kernel_driver:
        body += "\n\n" + _(
            "Your device already works with the built-in driver {}, which is "
            "the recommended option. Only install this third-party driver to "
            "work around a specific problem — it may conflict with the "
            "built-in one."
        ).format(kernel_driver)
    if "dkms" in package and secure_boot_enabled():
        body += "\n\n" + SECURE_BOOT_NOTICE
    if in_repo is False:
        body += "\n\n" + AUR_NOTICE
    return body


class PackageOperationMixin:
    """Progress and result handling shared by pages that run package
    operations, the only code that drives the progress dialog.
    """

    progress_dialog = None
    # Provided by the Gtk.Widget the mixin is combined with.
    get_root: Callable[[], Gtk.Root | None]

    def set_progress_dialog(self, dialog) -> None:
        self.progress_dialog = dialog

    def start_package_operation(
        self,
        manager,
        title: str,
        run: Callable[..., None],
        on_done: Callable[[bool, str | None], None],
    ) -> None:
        """Present the progress dialog and start *run*.

        *run* receives status/output/complete callbacks, e.g.
        ``functools.partial(manager.run_pamac_installer, [pkg])``.
        *on_done(success, error_hint)* runs on the GTK main loop.
        """
        if self.progress_dialog:
            self.progress_dialog.show_progress(title)
        try:
            run(
                status_callback=self._op_status,
                output_callback=self._op_output,
                complete_callback=lambda ok: GLib.idle_add(
                    self._op_complete, manager, ok, on_done
                ),
            )
        except Exception as error:  # noqa: BLE001 - shown in the open dialog
            on_done(False, f"{type(error).__name__}: {error}")

    # ProgressDialog marshals these to the main loop itself, so they are
    # safe to call from the worker thread.
    def _op_status(self, text: str) -> None:
        if self.progress_dialog:
            self.progress_dialog.set_status(text)

    def _op_output(self, line: str) -> None:
        if self.progress_dialog and line:
            self.progress_dialog.append_terminal_output(line)

    @staticmethod
    def _op_complete(manager, ok: bool, on_done) -> bool:
        on_done(ok, manager.last_error_hint)
        return False

    def _report_operation_result(
        self,
        success: bool,
        success_msg: str,
        failure_msg: str,
        hint: str | None,
        *,
        reboot: bool,
    ) -> None:
        """Show the final state, including the known cause of a failure;
        *reboot* when the change takes effect only on the next boot."""
        if success and reboot:
            window = self.get_root()
            if hasattr(window, "show_reboot_banner"):
                window.show_reboot_banner()
        if not self.progress_dialog:
            return
        if success:
            self.progress_dialog.show_success(success_msg)
        else:
            self.progress_dialog.show_error(
                f"{failure_msg}\n\n{hint}" if hint else failure_msg
            )


class BaseSection(PackageOperationMixin, Gtk.Box):
    """Base class for management sections with shared UI functionality."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        # No margins — the parent Clamp + content box handles them
        self._loading_box = None
        self._loading_timeout_id = 0
        self._refresh_handler = None
        self._planning_button: Gtk.Button | None = None

    def _show_loading(self) -> None:
        if self._loading_box is not None:
            return

        self._loading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self._loading_box.set_valign(Gtk.Align.CENTER)
        self._loading_box.set_halign(Gtk.Align.CENTER)
        self._loading_box.set_vexpand(True)

        spinner = Gtk.Spinner()
        spinner.set_size_request(32, 32)
        spinner.set_tooltip_text(_("Loading..."))
        spinner.update_property([Gtk.AccessibleProperty.LABEL], [_("Loading")])
        spinner.start()
        self._loading_box.append(spinner)

        self._loading_label = Gtk.Label(label=_("Loading..."))
        self._loading_label.add_css_class("dim-label")
        self._loading_box.append(self._loading_label)

        self.append(self._loading_box)
        self._loading_timeout_id = GLib.timeout_add(30000, self._on_loading_timeout)

    def _on_loading_timeout(self) -> bool:
        self._loading_timeout_id = 0
        self._loading_label.set_text(_("This is taking longer than usual…"))
        return GLib.SOURCE_REMOVE

    def _hide_loading(self) -> None:
        if self._loading_timeout_id:
            GLib.source_remove(self._loading_timeout_id)
            self._loading_timeout_id = 0
        if self._loading_box is not None:
            self.remove(self._loading_box)
            self._loading_box = None

    def planning(self) -> bool:
        """A plan runs in the background; its dialog follows."""
        return self._planning_button is not None

    def _plan_in_background(
        self,
        button: Gtk.Button,
        plan: Callable[[], object],
        on_plan: Callable[[object], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        """Run *plan()*, which queries pacman, off the main loop while
        *button* shows the wait; then *on_plan(result)* or *on_error(error)*.
        A second click while a plan runs does nothing."""
        if self._planning_button is not None:
            return
        label = button.get_label() or ""
        focused = button.has_focus()
        self._planning_button = button
        button.set_sensitive(False)
        button.set_child(Adw.Spinner())

        def finish(callback: Callable, value) -> bool:
            window = self.get_root()
            if window is not None and window.get_visible_dialog() is not None:
                # Another operation's dialog is open, perhaps its progress:
                # this plan's dialog waits until no dialog is.
                def retry(*_args) -> None:
                    if window.get_visible_dialog() is None:
                        window.disconnect(handler)
                        GLib.idle_add(finish, callback, value)

                handler = window.connect("notify::visible-dialog", retry)
                return GLib.SOURCE_REMOVE
            self._planning_button = None
            button.set_label(label)
            button.set_sensitive(True)
            # Lost while insensitive, unless the person moved it; the dialog
            # gives it back on closing.
            if focused and button.get_mapped() and window.focus_lost():
                button.grab_focus()
            callback(value)
            return GLib.SOURCE_REMOVE

        def work() -> None:
            try:
                result = plan()
            except Exception as error:  # noqa: BLE001 - shown in place of the dialog
                GLib.idle_add(finish, on_error, error)
                return
            GLib.idle_add(finish, on_plan, result)

        try:
            threading.Thread(target=work, daemon=True).start()
        except RuntimeError as error:  # Thread.start found no thread to start
            finish(on_error, error)

    def set_refresh_handler(self, handler) -> None:
        self._refresh_handler = handler

    def _confirm_driver_removal(
        self,
        installer: DriverInstaller,
        package: str,
        on_done: Callable[[bool, str | None], None],
    ) -> None:
        """Ask before *installer* removes a driver's package."""
        present_confirmation(
            self.get_root(),
            _("Remove Driver"),
            _("Remove {}?").format(package),
            _("Remove"),
            partial(
                self.start_package_operation,
                installer,
                _("Removing {}").format(package),
                partial(installer.remove_package, package),
                on_done,
            ),
            destructive=True,
        )

    def _request_refresh(self) -> None:
        if callable(self._refresh_handler):
            self._refresh_handler()
