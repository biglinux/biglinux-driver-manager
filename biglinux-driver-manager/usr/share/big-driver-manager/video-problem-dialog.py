"""The login dialog for a video problem: what happened, and its repair.

Started by big-driver-manager-cli's login notice (video-notice) with the
problem ``big-driver-manager-cli gpu problem`` named:

    python3 video-problem-dialog.py PROBLEM

An NVIDIA problem names the driver recommended for the card and offers to
install it, then to restart; the others open the Driver Manager's video page.
"""

import json
import os
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import core_path  # noqa: F401  # before anything from core
from core import initramfs, nvidia_modeset, video_diagnosis
from core.gpu_drivers import GpuDriverManager, VideoDriver
from gi.repository import Adw, Gio, GLib, Gtk
from ui import video_problem
from ui.base_page import PackageOperationMixin, present_message
from ui.progress_dialog import ProgressDialog
from utils.i18n import _
from utils.session_launch import open_driver_manager
from utils.state_file import replace_file
from utils.style_manager import StyleManager

# The main window's ID, so the dock shows the Driver Manager's icon.
_APP_ID = "br.com.biglinux.drivermanager"


def _ignored_path() -> str:
    config = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(config, "big-driver-manager", "ignored_video_problems.json")


def _ignored() -> list[str]:
    """The problems the person chose not to be shown at login again; the
    Driver Manager's home page still shows them."""
    try:
        with open(_ignored_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        print(f"Ignored video problems not read: {error}", file=sys.stderr)
        return []
    return (
        [entry for entry in data if isinstance(entry, str)]
        if isinstance(data, list)
        else []
    )


def _step_row(icon: str, title: str, subtitle: str) -> Adw.ActionRow:
    # Paths, modprobe.d lines and card names are text, never markup.
    row = Adw.ActionRow(title=title, subtitle=subtitle, use_markup=False)
    image = Gtk.Image(icon_name=icon, accessible_role=Gtk.AccessibleRole.PRESENTATION)
    row.add_prefix(image)
    return row


class VideoProblemWindow(PackageOperationMixin, Adw.ApplicationWindow):
    def __init__(self, application: Adw.Application, problem: str) -> None:
        # Room for the progress dialog's command output, which opens over it.
        super().__init__(application=application, default_width=720, default_height=560)
        self.set_title(_("Driver Manager"))
        self.set_progress_dialog(ProgressDialog(self))
        self._problem = problem
        self._driver: VideoDriver | None = None
        # True once the repair's target is known: a driver to install, or a
        # line to comment out.
        self._can_repair = False
        self._repaired = False
        repairable = problem in video_problem.REPAIRABLE

        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        page.set_valign(Gtk.Align.CENTER)
        page.set_margin_top(8)
        page.set_margin_bottom(24)
        page.set_margin_start(32)
        page.set_margin_end(32)
        page.append(self._build_hero(*video_diagnosis.problem_text(problem)))
        page.append(self._build_steps())
        page.append(self._build_actions())
        self._dismiss = Gtk.CheckButton(label=_("Don't show this at login again"))
        self._dismiss.set_halign(Gtk.Align.CENTER)
        page.append(self._dismiss)
        self.connect("close-request", self._on_close_request)
        self._steps.set_visible(repairable)
        if repairable:
            self._primary.set_label(_("Repair driver"))
            # Sensitive once the recommended driver is known.
            self._primary.set_sensitive(False)
            threading.Thread(target=self._find_driver, daemon=True).start()
        else:
            self._primary.set_label(_("Open Driver Manager"))
            self._open.set_visible(False)

        header = Adw.HeaderBar()
        header.add_css_class("flat")
        header.set_title_widget(Gtk.Box())
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        scrolled.set_child(page)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(scrolled)
        self.set_content(toolbar)
        self.set_default_widget(self._primary)
        # Not the selectable explanation, which would show a text cursor. An
        # insensitive button cannot take the focus.
        self.set_focus(self._later if repairable else self._primary)

    def _build_hero(self, title: str, body: str) -> Gtk.Box:
        """The badge, the problem's title and its explanation."""
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self._badge = Gtk.Box(halign=Gtk.Align.CENTER)
        self._badge.add_css_class("video-problem-badge")
        self._icon = Gtk.Image(
            icon_name="computer-symbolic",
            accessible_role=Gtk.AccessibleRole.PRESENTATION,
        )
        self._icon.set_pixel_size(40)
        self._icon.set_hexpand(True)
        self._badge.append(self._icon)
        hero.append(self._badge)
        self._title = Gtk.Label(
            label=title, wrap=True, justify=Gtk.Justification.CENTER
        )
        self._title.add_css_class("title-1")
        hero.append(self._title)
        self._body = Gtk.Label(
            label=body,
            wrap=True,
            justify=Gtk.Justification.CENTER,
            max_width_chars=72,
            selectable=True,
        )
        self._body.add_css_class("dim-label")
        hero.append(self._body)
        return hero

    def _build_steps(self) -> Adw.PreferencesGroup:
        """What the repair does, before the person agrees to it."""
        self._steps = Adw.PreferencesGroup(title=_("What the repair does"))
        self._driver_row = Adw.ActionRow(
            title=_("Checking the recommended driver…"), use_markup=False
        )
        self._driver_spinner = Adw.Spinner()
        self._driver_row.add_prefix(self._driver_spinner)
        self._steps.add(self._driver_row)
        self._last_steps = (
            _step_row(
                "dialog-password-symbolic",
                _("Asks for the administrator password"),
                _("The initramfs is rebuilt so the next boot reads the change.")
                if self._problem == video_problem.MODESET_OFF
                else _("Pamac lists the packages before it changes the system."),
            ),
            _step_row(
                "system-reboot-symbolic",
                _("Ends with a restart"),
                _("The driver starts working once the computer restarts."),
            ),
        )
        for row in self._last_steps:
            self._steps.add(row)
        return self._steps

    def _build_actions(self) -> Gtk.Box:
        """One row: dismiss, the full Driver Manager, then the main action."""
        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        actions.set_halign(Gtk.Align.CENTER)
        self._later = Gtk.Button(label=_("Not now"))
        self._later.connect("clicked", lambda _button: self.close())
        self._open = Gtk.Button(label=_("Open Driver Manager"))
        self._open.connect("clicked", self._on_open_manager)
        self._primary = Gtk.Button()
        self._primary.add_css_class("suggested-action")
        self._primary.connect("clicked", self._on_primary)
        for button in (self._later, self._open, self._primary):
            button.add_css_class("pill")
            actions.append(button)
        return actions

    def _find_driver(self) -> None:
        if self._problem == video_problem.MODESET_OFF:
            GLib.idle_add(
                self._show_sources,
                video_problem.modeset_sources(),
                initramfs.REBUILD_OWED.exists(),
            )
            return
        try:
            driver = video_problem.repair_driver(GpuDriverManager())
            card = video_problem.card_name()
        except Exception as error:  # noqa: BLE001 - shown in the dialog that waits for it
            GLib.idle_add(self._show_driver, None, "", str(error))
            return
        GLib.idle_add(self._show_driver, driver, card, "")

    def _show_sources(self, sources: list, rebuild_owed: bool) -> bool:
        """The modeset settings: the administrator's lines the repair comments
        out, then those it leaves (a package's file, the boot options). With
        none left to edit, an initramfs rebuild an earlier repair could not
        finish is still the repair's to do."""
        self._steps.remove(self._driver_row)
        for row in self._last_steps:
            self._steps.remove(row)
        editable = [s for s in sources if nvidia_modeset.editable(s)]
        for source in editable:
            self._steps.add(
                _step_row(
                    "document-edit-symbolic",
                    _("Comments out line {line} of {path}").format(
                        line=source.line, path=source.path
                    ),
                    source.text,
                )
            )
        for source in sources:
            if source.path is None:
                self._steps.add(
                    _step_row(
                        "dialog-warning-symbolic",
                        _("Remove {} from the boot options").format(source.text),
                        _(
                            "The boot loader's settings hold it, which the repair "
                            "cannot change."
                        ),
                    )
                )
            elif source not in editable:
                self._steps.add(
                    _step_row(
                        "dialog-warning-symbolic",
                        _("{path} turns it off on line {line}").format(
                            path=source.path, line=source.line
                        ),
                        _("A package owns that file, so the repair leaves it."),
                    )
                )
        if editable or rebuild_owed:
            for row in self._last_steps:
                self._steps.add(row)
            self._offer_repair()
        else:
            self._steps.set_visible(bool(sources))
            self._offer_manager()
        return False

    def _offer_repair(self) -> None:
        self._can_repair = True
        self._enable_primary()

    def _offer_manager(self) -> None:
        """No repair to do: what is left in the list is no step of one."""
        self._steps.set_title("")
        self._primary.set_label(_("Open Driver Manager"))
        self._open.set_visible(False)
        self._enable_primary()

    def _enable_primary(self) -> None:
        self._primary.set_sensitive(True)
        # Unless the person moved it meanwhile.
        if self.get_focus() is self._later:
            self.set_focus(self._primary)

    def _show_driver(self, driver: VideoDriver | None, card: str, error: str) -> bool:
        self._driver = driver
        self._driver_row.remove(self._driver_spinner)
        if driver is None:
            self._driver_row.add_prefix(
                Gtk.Image.new_from_icon_name("dialog-error-symbolic")
            )
            self._driver_row.set_title(
                _("Could not check the recommended driver")
                if error
                else _("No NVIDIA driver supports this video card.")
            )
            self._driver_row.set_subtitle(error)
            for row in self._last_steps:
                self._steps.remove(row)
            self._offer_manager()
            return False
        name = f"{driver.display_name} {driver.version}".strip()
        self._driver_row.add_prefix(Gtk.Image.new_from_icon_name("computer-symbolic"))
        self._driver_row.set_title(_("Installs the {}").format(name))
        if card:
            self._driver_row.set_subtitle(_("Recommended for {}").format(card))
        self._offer_repair()
        return False

    def _on_primary(self, button: Gtk.Button) -> None:
        if self._repaired:
            button.set_sensitive(False)
            threading.Thread(target=self._restart, daemon=True).start()
            return
        if not self._can_repair:
            self._on_open_manager(button)
            return
        video_problem.start_repair(
            self, self._problem, self._on_repair_done, self._driver
        )

    def _restart(self) -> None:
        try:
            result = subprocess.run(
                ["systemctl", "reboot"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            error = result.stderr.strip() if result.returncode else ""
        except (OSError, subprocess.TimeoutExpired) as failure:
            error = str(failure)
        if error:
            GLib.idle_add(self._restart_failed, error)

    def _restart_failed(self, error: str) -> bool:
        self._primary.set_sensitive(True)
        self.set_focus(self._primary)
        present_message(self, _("Could not restart"), error)
        return False

    def _on_repair_done(self, success: bool, hint: str | None) -> None:
        self._report_operation_result(
            success,
            video_problem.success_text(self._problem),
            _("Repairing the driver failed."),
            hint,
            reboot=False,
        )
        if not success:
            return
        self._repaired = True
        self._badge.add_css_class("repaired")
        self._icon.set_from_icon_name("emblem-ok-symbolic")
        self._title.set_label(_("NVIDIA driver repaired"))
        self._body.set_label(_("Restart the computer to use it."))
        self._steps.set_visible(False)
        self._primary.set_label(_("Restart now"))
        self._later.set_label(_("Later"))
        self._open.set_visible(False)

    def _on_close_request(self, _window: Gtk.Window) -> bool:
        if self._dismiss.get_active() and self._problem not in _ignored():
            try:
                replace_file(
                    _ignored_path(), json.dumps(sorted({*_ignored(), self._problem}))
                )
            except OSError as error:
                print(f"Ignored video problems not saved: {error}", file=sys.stderr)
        return False

    def _on_open_manager(self, _button: Gtk.Button) -> None:
        # Its home page leads with this problem and its repair.
        open_driver_manager()
        GLib.timeout_add(500, self.close)


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in video_diagnosis.PROBLEM_TEXT:
        print(f"Usage: {sys.argv[0]} PROBLEM", file=sys.stderr)
        sys.exit(1)
    if sys.argv[1] in _ignored():
        return
    app = Adw.Application(application_id=_APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("startup", lambda _app: StyleManager.get_default().load_styles())
    app.connect("activate", lambda a: VideoProblemWindow(a, sys.argv[1]).present())
    app.run([])


if __name__ == "__main__":
    main()
