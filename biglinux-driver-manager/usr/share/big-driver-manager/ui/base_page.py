"""What the pages share: changing packages behind the progress dialog, and
planning a change off the main loop.

A page reaches the window through its actions: ``win.refresh``,
``win.show-page``, ``win.show-all`` and ``win.recommend-restart``.
"""

import threading
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core import pamac_window
from core.operation import Operation
from gi.repository import Adw, GLib, Gtk

from ui.dialogs import present_confirmation
from ui.i18n import _
from ui.progress_dialog import ProgressDialog

RESTART_NOTICE = _("The change takes effect once the computer restarts.")
SECURE_BOOT_NOTICE = _(
    "Secure Boot is on and blocks drivers compiled on this computer: "
    "this driver will only work with Secure Boot turned off."
)


class PackageOperations:
    """For a widget that changes packages: only this drives the progress dialog."""

    progress_dialog: ProgressDialog
    # Of the Gtk.Widget this is combined with.
    activate_action: Callable[..., bool]

    def start_operation(
        self,
        title: str,
        work: Callable[[Operation], bool],
        on_done: Callable[[bool, str], None],
    ) -> None:
        """Show the progress dialog and run *work* in the background, such as
        ``functools.partial(pamac_window.apply, install=[package])``.
        *on_done(succeeded, failure)* runs on the GTK main loop."""
        self.progress_dialog.show_progress(title)
        Operation(
            self.progress_dialog.set_status,
            self.progress_dialog.append_terminal_output,
            partial(GLib.idle_add, on_done),
        ).start(work)

    def report_operation(
        self,
        success: bool,
        done: str,
        failed: str,
        reason: str,
        *,
        restart: bool = False,
    ) -> None:
        """Say how an operation ended, a failure with the known *reason*, and
        with *restart* that a success takes effect on the next boot only."""
        if success:
            if restart:
                self.activate_action("win.recommend-restart")
            self.progress_dialog.show_success(done)
        else:
            self.progress_dialog.show_error(f"{failed}\n\n{reason}".strip())


class BasePage(PackageOperations, Gtk.Box):
    """One page of the window."""

    def __init__(self, progress_dialog: ProgressDialog, spacing: int = 0) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
        self.progress_dialog = progress_dialog
        self._planning_button: Gtk.Button | None = None

    def change_packages(
        self,
        title: str,
        work: Callable[[Operation], bool],
        done: str,
        failed: str,
        *,
        restart: bool,
    ) -> None:
        """Run *work*, say how it ended and read every page again: a failed
        transaction may have changed packages too."""

        def finish(success: bool, reason: str) -> None:
            text = f"{done}\n\n{RESTART_NOTICE}" if restart else done
            self.report_operation(success, text, failed, reason, restart=restart)
            self.activate_action("win.refresh")

        self.start_operation(title, work, finish)

    def ask_install(
        self,
        name: str,
        work: Callable[[Operation], bool],
        *notes: str,
        restart: bool = False,
    ) -> None:
        """Ask before *work* installs *name*; *notes* are what to know first."""
        present_confirmation(
            self,
            _("Install Driver"),
            "\n\n".join((_("Install {}?").format(name), *notes)),
            _("Install"),
            partial(
                self.change_packages,
                _("Installing {}").format(name),
                work,
                _("{} was installed.").format(name),
                _("{} was not installed.").format(name),
                restart=restart,
            ),
        )

    def ask_removal(
        self,
        name: str,
        work: Callable[[Operation], bool] | None = None,
        *,
        restart: bool = False,
    ) -> None:
        """Ask before removing *name*, the package itself without *work*."""
        present_confirmation(
            self,
            _("Remove Driver"),
            _("Remove {}?").format(name),
            _("Remove"),
            partial(
                self.change_packages,
                _("Removing {}").format(name),
                work or partial(pamac_window.apply, remove=[name]),
                _("{} was removed.").format(name),
                _("{} was not removed.").format(name),
                restart=restart,
            ),
            destructive=True,
        )

    def planning(self) -> bool:
        """A plan runs in the background; its dialog follows."""
        return self._planning_button is not None

    def plan_in_background[T](
        self,
        button: Gtk.Button,
        plan: Callable[[], T],
        on_plan: Callable[[T], None],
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
        except RuntimeError as error:  # the system has no thread to give
            finish(on_error, error)
