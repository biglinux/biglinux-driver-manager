"""
Big Driver Manager - Secure Boot card (kernel page)

Secure Boot with the BigLinux key. Enabling installs big-secureboot,
setting up again runs it as root, disabling removes it (core/secureboot.py).
The card says where the machine is and what is left to do; it is hidden
where big-secureboot does not exist (outside BigCommunity) or the machine did
not boot in UEFI mode.
"""

import functools
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from core.package_manager import PackageManager, fetch_repo_package_set
from core.secureboot import (
    ACTIVE,
    CA_LOST,
    FAILED,
    KEY_MISSING,
    MOK_PASSWORD,
    NO_CA,
    NO_KERNEL,
    NO_SPACE,
    OFF,
    PENDING,
    SB_OFF,
    UNAVAILABLE,
    UNREPORTED,
    SecureBootManager,
)
from gi.repository import Adw, GLib, Gtk
from utils.i18n import _
from utils.ui_constants import ICON_SIZE_HEADER

from ui.base_page import PackageOperationMixin


def confirm_steps() -> str:
    """The blue screen, as the user will meet it after restarting."""
    return _(
        "Restart. On the blue screen, press a key, choose “Enroll MOK”, "
        "“Continue” and “Yes”, type the password {} and choose “Reboot”."
    ).format(MOK_PASSWORD)


def state_text(state: str) -> str:
    """What the card says in each state."""
    if state == OFF:
        return _(
            "Start with Secure Boot using the BigLinux key: the computer "
            "then only starts boot loaders and kernels with a trusted "
            "signature."
        )
    if state in (NO_CA, CA_LOST):
        return _(
            "This computer's firmware does not accept boot loaders signed by "
            "Microsoft for other systems, which Secure Boot with the "
            "BigLinux key needs. Turn on “Allow Microsoft 3rd Party UEFI "
            "CA” in the firmware settings, then open this page again."
        )
    if state == NO_SPACE:
        return _(
            "The firmware does not have enough free space to add the "
            "BigLinux key. Old crash reports it keeps usually fill it."
        )
    if state == NO_KERNEL:
        return _(
            "No installed kernel is signed with the BigLinux key: with Secure "
            "Boot on, this computer would not start. Install linux-big, then "
            "open this page again."
        )
    if state == FAILED:
        return _(
            "Secure Boot was not set up completely: with it on, this "
            "computer would not start. Set it up again."
        )
    if state == KEY_MISSING:
        return _(
            "The BigLinux key is not enrolled: the blue screen was skipped, "
            "or its request was lost. Request it again, then restart and "
            "confirm it."
        )
    if state == PENDING:
        return "\n".join(
            [
                _("One step is left, done only once:"),
                confirm_steps(),
                _("Only then turn on Secure Boot in the firmware settings."),
            ]
        )
    if state == SB_OFF:
        return _(
            "The BigLinux key is enrolled. Turn on Secure Boot in the "
            "computer's firmware settings (UEFI) to finish."
        )
    if state == ACTIVE:
        return _(
            "Secure Boot is on with the BigLinux key. Only signed kernel modules load."
        )
    if state == UNREPORTED:
        return "\n".join(
            [
                _(
                    "Secure Boot with the BigLinux key is installed. If its key "
                    "is not confirmed yet:"
                ),
                confirm_steps(),
                _("Only then turn on Secure Boot in the firmware settings."),
            ]
        )
    return ""


class SecureBootCard(PackageOperationMixin, Gtk.Box):
    """The Secure Boot card of the kernel page."""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.add_css_class("kernel-installed-card")
        self.set_margin_bottom(20)
        self.set_visible(False)
        self.manager = SecureBootManager(
            PackageManager.get_default(), fetch_repo_package_set
        )
        self._state = UNAVAILABLE

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for side in ("start", "end"):
            getattr(inner, f"set_margin_{side}")(16)
        inner.set_margin_top(14)
        inner.set_margin_bottom(14)
        self.append(inner)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon = Gtk.Image.new_from_icon_name("security-high-symbolic")
        icon.set_pixel_size(ICON_SIZE_HEADER)
        icon.set_valign(Gtk.Align.CENTER)
        header.append(icon)
        title = Gtk.Label(accessible_role=Gtk.AccessibleRole.HEADING)
        title.set_markup("<b>" + GLib.markup_escape_text(_("Secure Boot")) + "</b>")
        title.set_halign(Gtk.Align.START)
        title.set_hexpand(True)
        title.add_css_class("kernel-group-header")
        header.append(title)

        self._button = Gtk.Button()
        self._button.add_css_class("pill")
        self._button.set_valign(Gtk.Align.CENTER)
        self._button.connect("clicked", self._on_button_clicked)
        header.append(self._button)
        inner.append(header)

        self._text = Gtk.Label()
        self._text.set_halign(Gtk.Align.START)
        self._text.set_xalign(0)
        self._text.set_wrap(True)
        self._text.set_selectable(True)
        self._text.add_css_class("dim-label")
        inner.append(self._text)

    def set_progress_dialog(self, dialog) -> None:
        self.progress_dialog = dialog

    # -- state ---------------------------------------------------------

    def refresh(self, then=None) -> None:
        """Read the state off the main loop (pacman -Slq can take a while),
        then show it, or hand it to `then` on the main loop."""
        threading.Thread(target=self._read_state, args=(then,), daemon=True).start()

    def _read_state(self, then) -> None:
        try:
            state = self.manager.current_state()
        except Exception:  # noqa: BLE001 - never let the card break the kernel page
            state = UNAVAILABLE
        GLib.idle_add(then or self._show_state, state)

    def _show_state(self, state: str) -> bool:
        self._state = state
        self.set_visible(state != UNAVAILABLE)
        self._text.set_text(state_text(state))
        enabling = state in (OFF, FAILED, KEY_MISSING)
        # Enabling would not work here: nothing to click until it is fixed.
        # Without a signed kernel the package is installed, so it can go.
        self._button.set_visible(state not in (NO_CA, NO_SPACE))
        if state == OFF:
            self._button.set_label(_("Enable"))
        elif state in (FAILED, KEY_MISSING):
            # Both run the whole setup again, which may also rewrite the boot
            # entry: the label must not promise only the key.
            self._button.set_label(_("Set up again"))
        else:
            self._button.set_label(_("Disable"))
        self._button.remove_css_class(
            "destructive-action" if enabling else "suggested-action"
        )
        self._button.add_css_class(
            "suggested-action" if enabling else "destructive-action"
        )
        return False

    # -- actions -------------------------------------------------------

    def _on_button_clicked(self, _button: Gtk.Button) -> None:
        # The answer acts on the state the question was asked in: a refresh
        # while the dialog is open must not turn Enable into a repair.
        state = self._state
        # Setting up again only completes what enabling started: no question.
        if state in (FAILED, KEY_MISSING):
            self._on_response(None, "go", state)
            return
        dialog = Adw.AlertDialog()
        if state == OFF:
            dialog.set_heading(_("Enable Secure Boot?"))
            dialog.set_body(
                _(
                    "This installs the boot loaders signed with the "
                    "BigLinux key. Your boot menu stays as it is."
                )
                + "\n\n"
                + _(
                    "With Secure Boot on, the system only loads signed kernel "
                    "modules: the BigLinux ones are signed, modules built "
                    "locally with DKMS are not. Hibernation is not available "
                    "either."
                )
                + "\n\n"
                + confirm_steps()
            )
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("go", _("Enable"))
            dialog.set_response_appearance("go", Adw.ResponseAppearance.SUGGESTED)
        else:
            dialog.set_heading(_("Disable Secure Boot?"))
            dialog.set_body(
                _(
                    "This removes the BigLinux boot loaders.\n\n"
                    "If Secure Boot is on, turn it off in the firmware "
                    "settings before restarting, or the computer will not "
                    "start."
                )
            )
            dialog.add_response("cancel", _("Cancel"))
            dialog.add_response("go", _("Disable"))
            dialog.set_response_appearance("go", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_default_response("cancel")
        dialog.set_close_response("cancel")
        dialog.connect("response", self._on_response, state)
        dialog.present(self.get_root())

    def _on_response(
        self, _dialog: Adw.AlertDialog | None, response: str, state: str
    ) -> None:
        if response != "go":
            return
        enabling = state in (OFF, FAILED, KEY_MISSING)
        title = _("Enabling Secure Boot") if enabling else _("Disabling Secure Boot")
        if state == OFF:
            action = self.manager.enable
        elif enabling:
            action = self.manager.repair
        else:
            action = self.manager.disable
        self._button.set_sensitive(False)
        self._start_package_operation(
            self.manager,
            title,
            action,
            functools.partial(self._on_done, enabling),
        )

    def _on_done(self, enabling: bool, success: bool, hint: str | None) -> None:
        self._button.set_sensitive(True)
        PackageManager.get_default().invalidate_cache()
        if enabling and success:
            # Pamac reports success even when the install script's
            # "enable" failed: only the state says the restart is safe.
            self.refresh(functools.partial(self._report_enabled, hint))
            return
        self._report_operation_result(
            success,
            _("Secure Boot setup removed."),
            _(
                "Could not change the Secure Boot setup. Check the terminal "
                "output for details."
            ),
            hint,
            reboot=False,
        )
        self.refresh()

    def _report_enabled(self, hint: str | None, state: str) -> bool:
        # With the key already enrolled there is no blue screen: what is left
        # is what the card says for that state. A big-secureboot that records
        # nothing cannot say whether its setup worked: no restart is promised.
        if state == PENDING:
            done = _(
                "Secure Boot is set up. Restart and confirm the key on the blue screen."
            )
        else:
            done = state_text(state)
        # A state that names what stopped the setup says more than the log.
        self._report_operation_result(
            state in (PENDING, UNREPORTED, SB_OFF, ACTIVE),
            done,
            state_text(state)
            or _(
                "Could not change the Secure Boot setup. Check the terminal "
                "output for details."
            ),
            hint,
            reboot=state in (PENDING, SB_OFF),
        )
        return self._show_state(state)
