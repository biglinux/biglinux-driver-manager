"""Standalone GTK4/Adw dialog for driver availability notifications.

Launched by udev-notify.sh (hotplug) or login-check-drivers.sh (timer).
Shows available driver info and lets the user open Driver Manager or ignore.

Usage:
    python3 udev-driver-dialog.py BUS VID DID CATEGORY DRIVER_NAME PACKAGE DESCRIPTION

BUS is one of: usb, pci, firmware
VID:DID is the device ID pair (or 0000:0000 for firmware)
CATEGORY is: device-ids, firmware, printer, scanner
DRIVER_NAME is the human-readable driver folder name
PACKAGE is the pacman package to install
DESCRIPTION is a brief explanation of the driver
"""

import gettext
import json
import os
import subprocess
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk
from utils.state_file import replace_file

# Use the same app ID as the main desktop file so Wayland taskbar/dock
# resolves the proper icon instead of a generic fallback.
_APP_ID = "br.com.biglinux.drivermanager"
_DOMAIN = "biglinux-driver-manager"

# --- i18n ---
_locale_dir = "/usr/share/locale"
_script_dir = os.path.dirname(os.path.abspath(__file__))
_share_locale = os.path.join(os.path.dirname(os.path.dirname(_script_dir)), "locale")
if os.path.isdir(_share_locale):
    _locale_dir = _share_locale

gettext.bindtextdomain(_DOMAIN, _locale_dir)
gettext.textdomain(_DOMAIN)
_ = gettext.gettext


# --- Blacklist helpers ---
def _blacklist_path() -> str:
    config_dir = os.environ.get(
        "XDG_CONFIG_HOME", os.path.join(os.path.expanduser("~"), ".config")
    )
    return os.path.join(config_dir, "big-driver-manager", "ignored_devices.json")


def _load_blacklist() -> list[str]:
    """The ignored device keys; ValueError when the file is not a list."""
    try:
        with open(_blacklist_path(), encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return []
    if not isinstance(data, list):
        raise ValueError(f"{_blacklist_path()}: not a list of device keys")  # noqa: TRY004 - damaged content, not an argument type
    return data


def _save_blacklist(entries: list[str]) -> None:
    replace_file(_blacklist_path(), json.dumps(sorted(set(entries)), indent=2))


def _blacklist_key(category: str, vid: str, did: str, package: str) -> str:
    if category == "firmware":
        return f"fw:{package}"
    return f"{vid}:{did}".upper()


def _is_blacklisted(key: str) -> bool:
    """True if the user chose "Don't alert for this device again".

    Checked here because udev-notify.sh (hotplug) runs as root and never
    reads the user's list — only the login check did.
    """
    try:
        ignored = _load_blacklist()
    except (OSError, ValueError) as error:
        print(f"Ignored devices not read: {error}", file=sys.stderr)
        return False
    return key.upper() in {entry.upper() for entry in ignored}


# --- Parse CLI args ---
def _parse_args() -> tuple[str, str, str, str, str, str, str] | None:
    if len(sys.argv) < 8:
        return None
    return (
        sys.argv[1],  # bus
        sys.argv[2],  # vid
        sys.argv[3],  # did
        sys.argv[4],  # category
        sys.argv[5],  # driver_name
        sys.argv[6],  # package
        sys.argv[7],  # description
    )


# --- Build title by category ---
def _title_for_category(category: str) -> str:
    titles = {
        "firmware": _("Firmware available"),
        "printer": _("Printer driver available"),
        "scanner": _("Scanner driver available"),
    }
    return titles.get(category, _("Driver available"))


def _action_info_text(category: str) -> str:
    if category == "firmware":
        return _("Open Driver Manager to review and install this firmware.")
    return _("Open Driver Manager to review and install this driver.")


class DriverDialog(Adw.Application):
    """Single-window Adw app showing a driver notification dialog."""

    def __init__(
        self,
        bus: str,
        vid: str,
        did: str,
        category: str,
        driver_name: str,
        package: str,
        description: str,
    ) -> None:
        super().__init__(application_id=_APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self._bus = bus
        self._vid = vid
        self._did = did
        self._category = category
        self._driver_name = driver_name
        self._package = package
        self._description = description

    def do_activate(self) -> None:
        win = Adw.ApplicationWindow(
            application=self, default_width=440, default_height=-1
        )
        win.set_title(_("Driver Manager"))
        win.set_resizable(False)
        win.connect("close-request", self._on_close_request)

        header = Gtk.HeaderBar()
        header.set_show_title_buttons(True)
        win.set_titlebar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(24)
        box.set_margin_bottom(24)
        box.set_margin_start(24)
        box.set_margin_end(24)

        # Title
        title = _title_for_category(self._category)
        title_label = Gtk.Label(label=title)
        title_label.add_css_class("title-1")
        box.append(title_label)

        # Driver name
        name_label = Gtk.Label(label=self._driver_name)
        name_label.add_css_class("title-3")
        name_label.set_wrap(True)
        box.append(name_label)

        # Description
        if self._description:
            desc_label = Gtk.Label(label=self._description)
            desc_label.set_wrap(True)
            desc_label.set_xalign(0)
            desc_label.add_css_class("dim-label")
            box.append(desc_label)

        # Action hint
        action_label = Gtk.Label(label=_action_info_text(self._category))
        action_label.set_wrap(True)
        action_label.set_xalign(0)
        action_label.add_css_class("dim-label")
        box.append(action_label)

        # Package info
        pkg_label = Gtk.Label(label=f"📦 {self._package}")
        pkg_label.set_xalign(0)
        box.append(pkg_label)

        # Ignore switch
        ignore_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        ignore_row.set_margin_top(8)
        self._ignore_switch = Gtk.Switch()
        self._ignore_switch.set_valign(Gtk.Align.CENTER)

        if self._category == "firmware":
            ignore_label_text = _("Don't alert for this firmware again")
        else:
            ignore_label_text = _("Don't alert for this device again")
        ignore_label = Gtk.Label(label=ignore_label_text)
        ignore_label.set_hexpand(True)
        ignore_label.set_xalign(0)

        ignore_row.append(ignore_label)
        ignore_row.append(self._ignore_switch)
        box.append(ignore_row)

        # Buttons
        btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        btn_box.set_margin_top(12)
        btn_box.set_halign(Gtk.Align.END)

        close_btn = Gtk.Button(label=_("Close"))
        close_btn.connect("clicked", self._on_close)
        btn_box.append(close_btn)

        open_btn = Gtk.Button(label=_("Open Driver Manager"))
        open_btn.add_css_class("suggested-action")
        open_btn.connect("clicked", self._on_open_manager)
        btn_box.append(open_btn)

        box.append(btn_box)
        win.set_content(box)
        win.present()

    def _blacklist_key(self) -> str:
        return _blacklist_key(self._category, self._vid, self._did, self._package)

    def _maybe_blacklist(self) -> None:
        if self._ignore_switch.get_active():
            try:
                bl = _load_blacklist()
            except (OSError, ValueError) as error:
                # Entries that cannot be read cannot be kept either.
                print(f"Ignored devices not read: {error}", file=sys.stderr)
                bl = []
            bl.append(self._blacklist_key())
            _save_blacklist(bl)

    def _on_close_request(self, _win: Gtk.Window) -> bool:
        self._maybe_blacklist()
        return False

    def _on_close(self, _btn: Gtk.Button) -> None:
        self._maybe_blacklist()
        self.quit()

    def _on_open_manager(self, _btn: Gtk.Button) -> None:
        self._maybe_blacklist()
        # Launch big-driver-manager in the user session scope so it survives
        # after this transient dialog process exits. --install opens the
        # driver's page with the install confirmation already shown.
        try:
            subprocess.Popen(
                [
                    "systemd-run",
                    "--user",
                    "--scope",
                    "--",
                    "big-driver-manager",
                    "--install",
                    self._package,
                ],
                start_new_session=True,
            )
        except OSError:
            pass
        # Give a moment for the process to spawn, then quit
        GLib.timeout_add(500, self.quit)


def main() -> None:
    args = _parse_args()
    if args is None:
        print(
            f"Usage: {sys.argv[0]} BUS VID DID CATEGORY DRIVER_NAME PACKAGE DESCRIPTION",
            file=sys.stderr,
        )
        sys.exit(1)

    bus, vid, did, category, driver_name, package, description = args
    if _is_blacklisted(_blacklist_key(category, vid, did, package)):
        sys.exit(0)
    app = DriverDialog(bus, vid, did, category, driver_name, package, description)
    app.run([])


if __name__ == "__main__":
    main()
