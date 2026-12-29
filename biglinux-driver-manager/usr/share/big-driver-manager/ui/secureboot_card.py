"""The Secure Boot card of the kernel page.

Enabling installs big-secureboot, setting up again runs it as root and
disabling removes it (core.secureboot). The card says where the computer is and
what is left to do. It is hidden where big-secureboot does not exist (outside
BigCommunity) and on a computer that did not start in UEFI mode.
"""

import threading
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
from core import secureboot
from core.logging_config import get_logger
from core.pacman import shared_lists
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
)
from core.subprocess_env import CommandError
from gi.repository import GLib, Gtk

from ui.base_page import PackageOperations
from ui.dialogs import present_confirmation
from ui.i18n import _
from ui.progress_dialog import ProgressDialog
from ui.widgets import (
    DESTRUCTIVE,
    ICON_SIZE_HEADER,
    SUGGESTED,
    note,
    section_card,
    theme_icon,
)

_logger = get_logger("SecureBootCard")

# The blue screen, as the person will meet it after restarting.
CONFIRM_STEPS = _(
    "Restart. On the blue screen, press a key, choose “Enroll MOK”, "
    "“Continue” and “Yes”, type the password {} and choose “Reboot”."
).format(MOK_PASSWORD)
_NO_THIRD_PARTY_CA = _(
    "This computer's firmware does not accept boot loaders signed by "
    "Microsoft for other systems, which Secure Boot with the "
    "BigLinux key needs. Turn on “Allow Microsoft 3rd Party UEFI "
    "CA” in the firmware settings, then open this page again."
)
_THEN_TURN_ON = _("Only then turn on Secure Boot in the firmware settings.")

STATE_TEXTS = {
    UNAVAILABLE: "",
    OFF: _(
        "Start with Secure Boot using the BigLinux key: the computer "
        "then only starts boot loaders and kernels with a trusted "
        "signature."
    ),
    NO_CA: _NO_THIRD_PARTY_CA,
    CA_LOST: _NO_THIRD_PARTY_CA,
    NO_SPACE: _(
        "The firmware does not have enough free space to add the "
        "BigLinux key. Old crash reports it keeps usually fill it."
    ),
    NO_KERNEL: _(
        "No installed kernel is signed with the BigLinux key: with Secure "
        "Boot on, this computer would not start. Install linux-big, then "
        "open this page again."
    ),
    FAILED: _(
        "Secure Boot was not set up completely: with it on, this "
        "computer would not start. Set it up again."
    ),
    KEY_MISSING: _(
        "The BigLinux key is not enrolled: the blue screen was skipped, "
        "or its request was lost. Request it again, then restart and "
        "confirm it."
    ),
    PENDING: "\n".join(
        (_("One step is left, done only once:"), CONFIRM_STEPS, _THEN_TURN_ON)
    ),
    SB_OFF: _(
        "The BigLinux key is enrolled. Turn on Secure Boot in the "
        "computer's firmware settings (UEFI) to finish."
    ),
    ACTIVE: _(
        "Secure Boot is on with the BigLinux key. Only signed kernel modules load."
    ),
    UNREPORTED: "\n".join(
        (
            _(
                "Secure Boot with the BigLinux key is installed. If its key "
                "is not confirmed yet:"
            ),
            CONFIRM_STEPS,
            _THEN_TURN_ON,
        )
    ),
}

# Enabling started and did not finish: setting up again completes it.
_INCOMPLETE = (FAILED, KEY_MISSING)


class SecureBootCard(PackageOperations, Gtk.Box):
    def __init__(self, progress_dialog: ProgressDialog) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, visible=False)
        self.progress_dialog = progress_dialog
        self._state = UNAVAILABLE
        self._button = Gtk.Button(valign=Gtk.Align.CENTER, css_classes=("pill",))
        self._button.connect("clicked", self._on_button_clicked)
        self._text = note("")
        self._text.set_selectable(True)
        card, content = section_card(
            theme_icon("security-high-symbolic", ICON_SIZE_HEADER),
            _("Secure Boot"),
            edge="edge-green",
            status=self._button,
        )
        content.append(self._text)
        self.append(card)

    def refresh(self, then: Callable[[str], bool] | None = None) -> None:
        """Read the state off the main loop, as it asks pacman, then show it or
        hand it to *then*."""
        threading.Thread(target=self._read_state, args=(then,), daemon=True).start()

    def _read_state(self, then: Callable[[str], bool] | None) -> None:
        try:
            state = secureboot.current_state()
        except CommandError as error:
            _logger.warning("Secure Boot state unknown: %s", error)
            state = UNAVAILABLE
        GLib.idle_add(then or self._show_state, state)

    def _show_state(self, state: str) -> bool:
        self._state = state
        self.set_visible(state != UNAVAILABLE)
        self._text.set_text(STATE_TEXTS[state])
        # Enabling would not work here: nothing to click until it is fixed.
        # Without a signed kernel the package is installed, so it can go.
        self._button.set_visible(state not in (NO_CA, NO_SPACE))
        if state == OFF:
            label, style = _("Enable"), SUGGESTED
        elif state in _INCOMPLETE:
            # Both run the whole setup again, which may also rewrite the boot
            # entry: the label must not promise only the key.
            label, style = _("Set up again"), SUGGESTED
        else:
            label, style = _("Disable"), DESTRUCTIVE
        self._button.set_label(label)
        self._button.set_css_classes(("pill", style))
        return GLib.SOURCE_REMOVE

    def _on_button_clicked(self, _button: Gtk.Button) -> None:
        # Each answer is tied to the state its question was asked in: a refresh
        # while the dialog is open must not turn Enable into a repair.
        if self._state in _INCOMPLETE:
            # Only completes what enabling started: no question.
            self._set_up(secureboot.repair)
        elif self._state == OFF:
            present_confirmation(
                self,
                _("Enable Secure Boot?"),
                "\n\n".join(
                    (
                        _(
                            "This installs the boot loaders signed with the "
                            "BigLinux key. Your boot menu stays as it is."
                        ),
                        _(
                            "With Secure Boot on, the system only loads signed "
                            "kernel modules: the BigLinux ones are signed, modules "
                            "built locally with DKMS are not. Hibernation is not "
                            "available either."
                        ),
                        CONFIRM_STEPS,
                    )
                ),
                _("Enable"),
                partial(self._set_up, secureboot.enable),
            )
        else:
            present_confirmation(
                self,
                _("Disable Secure Boot?"),
                _(
                    "This removes the BigLinux boot loaders.\n\n"
                    "If Secure Boot is on, turn it off in the firmware "
                    "settings before restarting, or the computer will not "
                    "start."
                ),
                _("Disable"),
                self._remove_setup,
                destructive=True,
            )

    def _set_up(self, action: Callable) -> None:
        self.start_operation(_("Enabling Secure Boot"), action, self._on_set_up)

    def _remove_setup(self) -> None:
        self.start_operation(
            _("Disabling Secure Boot"), secureboot.disable, self._on_removed
        )

    def _on_set_up(self, success: bool, reason: str) -> None:
        shared_lists().refresh()
        if success:
            # Pamac reports success even when the install script's "enable"
            # failed: only the state says the restart is safe.
            self.refresh(partial(self._report_set_up, reason))
        else:
            self._report_failure(reason)

    def _on_removed(self, success: bool, reason: str) -> None:
        shared_lists().refresh()
        if success:
            self.report_operation(True, _("Secure Boot setup removed."), "", "")
            self.refresh()
        else:
            self._report_failure(reason)

    def _report_failure(self, reason: str) -> None:
        self.report_operation(
            False, "", _("Could not change the Secure Boot setup."), reason
        )
        self.refresh()

    def _report_set_up(self, reason: str, state: str) -> bool:
        # With the key already enrolled there is no blue screen: what is left
        # is what the card says for that state. A big-secureboot that records
        # nothing cannot say whether its setup worked: no restart is promised.
        done = (
            _("Secure Boot is set up. Restart and confirm the key on the blue screen.")
            if state == PENDING
            else STATE_TEXTS[state]
        )
        # A state that names what stopped the setup says more than the log.
        failed = (state != OFF and STATE_TEXTS[state]) or _(
            "Could not change the Secure Boot setup."
        )
        self.report_operation(
            state in (PENDING, UNREPORTED, SB_OFF, ACTIVE),
            done,
            failed,
            reason,
            restart=state in (PENDING, SB_OFF),
        )
        return self._show_state(state)
