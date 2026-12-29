"""The login dialog for a video problem: what happened, and its repair.

    python3 video-problem-dialog.py PROBLEM

The login notice (video-notice) gives the problem that
``big-driver-manager-cli gpu problem`` named. An NVIDIA one is repaired here;
the others open the Driver Manager.
"""

import subprocess
import sys
import threading
from collections.abc import Callable
from functools import partial

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import core_path  # noqa: F401  (must precede the ui and core imports)
from core import initramfs, nvidia_modeset, video_diagnosis
from core.constants import CONFIG_DIR
from core.gpu_drivers import VideoDriver
from core.nvidia_modeset import ModesetSource
from gi.repository import Adw, GLib, Gtk
from ui import video_problem
from ui.base_page import PackageOperations
from ui.dialogs import present_message
from ui.i18n import _
from ui.launch import open_driver_manager, run_window
from ui.progress_dialog import ProgressDialog
from ui.state_file import add_ignored, read_ignored
from ui.widgets import SUGGESTED, clear_box, heading, note, padded_box, theme_icon

# The problems not shown at login again; the home page still shows them.
IGNORED_FILE = f"{CONFIG_DIR}/ignored_video_problems.json"

_ICON_SIZE = 40


def _step(icon: str, title: str, subtitle: str = "") -> Adw.ActionRow:
    # Paths, modprobe.d lines and card names are text, never markup.
    row = Adw.ActionRow(use_markup=False, title=title, subtitle=subtitle)
    row.add_prefix(theme_icon(icon, 16))
    return row


class VideoProblemWindow(PackageOperations, Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, problem: str) -> None:
        # Room for the progress dialog's command output, which opens over it.
        super().__init__(
            application=application,
            title=_("Driver Manager"),
            default_width=720,
            default_height=640,
        )
        self.progress_dialog = ProgressDialog(self)
        self._problem = problem
        # What the main button does.
        self._action: Callable[[], None] = self._open_manager

        page = padded_box(spacing=20, sides=32, ends=16)
        page.set_valign(Gtk.Align.CENTER)
        page.append(self._build_explanation(*video_diagnosis.problem_text(problem)))
        self._steps = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        page.append(self._steps)
        self._ignore = Gtk.CheckButton(
            label=_("Don't show this at login again"), halign=Gtk.Align.CENTER
        )
        actions = padded_box(spacing=12, sides=32, ends=16)
        actions.append(self._build_buttons())
        actions.append(self._ignore)
        self.connect("close-request", self._on_close_request)

        toolbar = Adw.ToolbarView(
            content=Gtk.ScrolledWindow(
                hscrollbar_policy=Gtk.PolicyType.NEVER, child=page
            )
        )
        toolbar.add_top_bar(Adw.HeaderBar(show_title=False))
        toolbar.add_bottom_bar(actions)
        self.set_content(toolbar)
        self.set_default_widget(self._primary)

        if problem in video_problem.REPAIRABLE:
            self._primary.set_label(_("Repair driver"))
            self._primary.set_sensitive(False)
            waiting = Adw.ActionRow(title=_("Checking the recommended driver…"))
            waiting.add_prefix(Adw.Spinner())
            self._show_steps(_("What the repair does"), waiting)
            # An insensitive button cannot take the focus, and the selectable
            # explanation would show a text cursor.
            self.set_focus(self._later)
            threading.Thread(target=self._prepare_repair, daemon=True).start()
        else:
            self._offer_manager()
            self.set_focus(self._primary)

    def _build_explanation(self, title: str, body: str) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._icon = theme_icon("computer-symbolic", _ICON_SIZE)
        self._icon.set_hexpand(True)
        self._badge = Gtk.Box(
            halign=Gtk.Align.CENTER, css_classes=("video-problem-badge",)
        )
        self._badge.append(self._icon)
        box.append(self._badge)
        self._title = heading(title, "title-1")
        self._body = note(body)
        self._body.set_max_width_chars(72)
        self._body.set_selectable(True)
        for label in (self._title, self._body):
            label.set_xalign(0.5)
            label.set_justify(Gtk.Justification.CENTER)
            box.append(label)
        return box

    def _build_buttons(self) -> Gtk.Box:
        self._later = Gtk.Button(label=_("Not now"))
        self._later.connect("clicked", lambda _button: self.close())
        self._open = Gtk.Button(label=_("Open Driver Manager"))
        self._open.connect("clicked", lambda _button: self._open_manager())
        self._primary = Gtk.Button()
        self._primary.connect("clicked", lambda _button: self._action())
        buttons = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        for button in (self._later, self._open, self._primary):
            button.add_css_class("pill")
            buttons.append(button)
        self._primary.add_css_class(SUGGESTED)
        return buttons

    def _show_steps(self, title: str, *rows: Adw.ActionRow) -> None:
        clear_box(self._steps)
        if rows:
            group = Adw.PreferencesGroup(title=title)
            for row in rows:
                group.add(row)
            self._steps.append(group)

    def _offer(self, label: str, action: Callable[[], None]) -> None:
        """What the main button does from now on."""
        self._action = action
        self._primary.set_label(label)
        self._primary.set_sensitive(True)
        # Unless the person moved it meanwhile.
        if self.get_focus() is self._later:
            self._primary.grab_focus()

    def _offer_manager(self) -> None:
        self._open.set_visible(False)
        self._offer(_("Open Driver Manager"), self._open_manager)

    def _offer_repair(self, driver: VideoDriver | None = None) -> None:
        self._offer(
            _("Repair driver"),
            partial(
                video_problem.start_repair,
                self,
                self._problem,
                self._on_repaired,
                driver,
            ),
        )

    def _prepare_repair(self) -> None:
        """What the repair would do, off the main loop: it asks pacman."""
        if self._problem == video_problem.MODESET_OFF:
            GLib.idle_add(
                self._show_modeset_repair,
                video_problem.modeset_sources(),
                initramfs.REBUILD_OWED.exists(),
            )
            return
        try:
            driver = video_problem.recommended_driver()
            card = video_problem.card_name()
        except Exception as error:  # noqa: BLE001 - shown in place of the driver
            GLib.idle_add(
                self._show_no_driver,
                _("Could not check the recommended driver"),
                str(error),
            )
            return
        if driver is None:
            GLib.idle_add(
                self._show_no_driver, _("No NVIDIA driver supports this graphics card.")
            )
        else:
            GLib.idle_add(self._show_driver_repair, driver, card)

    def _show_no_driver(self, title: str, reason: str = "") -> None:
        self._show_no_repair(_step("dialog-error-symbolic", title, reason))

    def _show_no_repair(self, *steps: Adw.ActionRow) -> None:
        # The explanation promises the repair.
        self._body.set_visible(False)
        self._show_steps("", *steps)
        self._offer_manager()

    def _show_driver_repair(self, driver: VideoDriver, card: str) -> None:
        name = f"{driver.display_name} {driver.version}".strip()
        self._show_steps(
            _("What the repair does"),
            _step(
                "computer-symbolic",
                _("Installs the {}").format(name),
                _("Recommended for {}").format(card) if card else "",
            ),
            *self._last_steps(
                _("Pamac lists the packages before it changes the system.")
            ),
        )
        self._offer_repair(driver)

    def _show_modeset_repair(
        self, sources: list[ModesetSource], rebuild_owed: bool
    ) -> None:
        """The administrator's lines the repair comments out, then the settings
        it leaves. With none left to edit, an initramfs rebuild an earlier
        repair could not finish is still the repair's to do."""
        edited = [source for source in sources if nvidia_modeset.editable(source)]
        steps = [
            _step(
                "document-edit-symbolic",
                _("Comments out line {line} of {path}").format(
                    line=source.line, path=source.path
                ),
                # A comment on the line may not be UTF-8.
                source.text.encode(errors="replace").decode(),
            )
            for source in edited
        ]
        for source in sources:
            if source.path is None:
                title = _("Remove {} from the boot options").format(source.text)
                reason = _(
                    "The boot loader's settings turn it off, and the repair cannot "
                    "change them."
                )
            elif source not in edited:
                title = _("{path} turns it off on line {line}").format(
                    path=source.path, line=source.line
                )
                reason = _("A package owns that file, so the repair leaves it.")
            else:
                continue
            steps.append(_step("dialog-warning-symbolic", title, reason))
        if edited or rebuild_owed:
            steps += self._last_steps(
                _("The initramfs is rebuilt so the next boot reads the change.")
            )
            self._show_steps(_("What the repair does"), *steps)
            self._offer_repair()
        else:
            self._show_no_repair(*steps)

    @staticmethod
    def _last_steps(password_reason: str) -> list[Adw.ActionRow]:
        return [
            _step(
                "dialog-password-symbolic",
                _("Asks for the administrator password"),
                password_reason,
            ),
            _step(
                "system-reboot-symbolic",
                _("Ends with a restart"),
                _("The driver starts working once the computer restarts."),
            ),
        ]

    def _on_repaired(self, success: bool, reason: str) -> None:
        self.report_operation(
            success,
            video_problem.success_text(self._problem),
            _("Repairing the driver failed."),
            reason,
        )
        if success:
            self._badge.add_css_class("repaired")
            self._icon.set_from_icon_name("emblem-ok-symbolic")
            self._title.set_label(_("NVIDIA driver repaired"))
            self._body.set_label(_("Restart the computer to use it."))
            self._show_steps("")
            self._later.set_label(_("Later"))
            self._open.set_visible(False)
            self._ignore.set_visible(False)
            self._offer(_("Restart now"), self._restart)

    def _restart(self) -> None:
        self._primary.set_sensitive(False)

        def run() -> None:
            try:
                result = subprocess.run(
                    ["systemctl", "reboot"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                GLib.idle_add(self._restart_failed, str(error))
            else:
                if result.returncode:
                    GLib.idle_add(self._restart_failed, result.stderr.strip())

        threading.Thread(target=run, daemon=True).start()

    def _restart_failed(self, error: str) -> None:
        self._primary.set_sensitive(True)
        self._primary.grab_focus()
        present_message(self, _("Could not restart"), error)

    def _open_manager(self) -> None:
        # Its home page leads with this problem and its repair.
        open_driver_manager(self)
        self.close()

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        if self._ignore.get_active():
            add_ignored(IGNORED_FILE, self._problem)
        return False


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in video_diagnosis.PROBLEM_TEXT:
        sys.exit(f"Usage: {sys.argv[0]} PROBLEM")
    problem = sys.argv[1]
    if problem in read_ignored(IGNORED_FILE):
        return
    run_window(lambda app: VideoProblemWindow(app, problem))


if __name__ == "__main__":
    main()
