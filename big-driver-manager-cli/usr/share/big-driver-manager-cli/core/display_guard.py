"""The login screen, watched while it starts: when none appears, it is started
again drawn in software, or with nouveau.

Where the display manager reads the software settings (SAFE_VIDEO_DISPLAY_MANAGERS)
the login screen starts again in software, whatever the GPU. Under LightDM the
NVIDIA driver alone is blamed and nouveau takes the card, for this boot and the
next ones. An NVIDIA driver without Wayland support where no X11 session is
installed gets nouveau first under the former too; only when nouveau does not
bind is it loaded back and the login screen drawn in software.
"""

from __future__ import annotations

import fcntl
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

from core import (
    gpu_fallback,
    initramfs,
    nvidia_branches,
    pacman,
    pci,
    running_system,
    safe_video,
    term,
)
from core.i18n import _
from core.subprocess_env import CommandError

GRAPHICAL_TYPES = frozenset({"x11", "wayland", "mir"})


def visible_session(
    sessions: list[dict[str, str]],
    draws: Callable[[str], bool] = lambda uid: True,
) -> bool:
    """A login screen or user session the screen shows (logind properties).

    ``draws(uid)`` tells whether a process of that account holds a DRM card
    open, as a compositor does; without it, every greeter session counts. A
    graphical greeter session outlives its compositor: Plasma Login keeps it
    when KWin crashes, greetd's BigLinux greeter falls back to text in it.
    Xorg draws as root for an x11 one; a text login screen or session shows
    on the console as it is.
    """
    for s in sessions:
        if s.get("State") not in ("active", "online") or s.get("Remote") == "yes":
            continue
        kind, role = s.get("Type"), s.get("Class")
        if role == "user" and (kind in GRAPHICAL_TYPES or kind == "tty"):
            return True
        if role == "greeter" and kind in ("x11", "tty"):
            return True
        if role == "greeter" and kind in GRAPHICAL_TYPES and draws(s.get("User", "")):
            return True
    return False


DISPLAY_TIMEOUT = 120  # seconds for a login screen or session to appear
DISPLAY_POLL = 5

# A greeter session left without its compositor longer than this is a black
# screen, not one still starting on a slow disk.
GREETER_GRACE = 45
DISPLAY_MANAGER = Path("/etc/systemd/system/display-manager.service")
SAFE_VIDEO_VERSIONS = Path("/usr/lib/big-driver-manager/safe-video-versions")


def _logind_sessions() -> list[dict[str, str]] | None:
    """Graphical-session properties of every session; None when logind could
    not be asked, which must never read as "no session"."""

    def run(*args: str) -> str | None:
        try:
            result = subprocess.run(
                ["loginctl", *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return result.stdout if result.returncode == 0 else None

    listing = run("list-sessions", "--no-legend")
    if listing is None:
        return None
    sessions = []
    for line in listing.splitlines():
        if not line.split():
            continue
        properties = run(
            "show-session",
            line.split()[0],
            "-p",
            "Type",
            "-p",
            "Class",
            "-p",
            "State",
            "-p",
            "Remote",
            "-p",
            "Name",
            "-p",
            "User",
            "-p",
            "Id",
        )
        if properties is None:
            continue  # the session ended between the two queries
        sessions.append(
            dict(item.split("=", 1) for item in properties.splitlines() if "=" in item)
        )
    return sessions


PROC = Path("/proc")


def _holds_card(process: Path) -> bool:
    for fd in (process / "fd").iterdir():
        try:
            if os.readlink(fd).startswith("/dev/dri/card"):
                return True
        except FileNotFoundError:
            continue  # closed since it was listed
    return False


def _drm_holders() -> dict[str, set[int]]:
    """The processes of each account, root aside, holding a DRM card open:
    the compositors, which take the card from logind."""
    holders: dict[str, set[int]] = {}
    for process in PROC.iterdir():
        if not process.name.isdigit():
            continue
        try:
            # The real uid: /proc/PID itself is root's for a non-dumpable process.
            # Bytes: a process names itself, in any encoding.
            status = (process / "status").read_bytes()
            uid = int(status.split(b"\nUid:", 1)[1].split()[0])
            if uid != 0 and _holds_card(process):
                holders.setdefault(str(uid), set()).add(int(process.name))
        except OSError:
            continue  # the process ended while being read
    return holders


def _wait_for_display() -> str | None:
    """None once a login screen or session draws, or when logind cannot be
    asked; otherwise why the screen stayed black."""
    deadline = time.monotonic() + DISPLAY_TIMEOUT
    without_compositor_since = None
    previous: dict[str, set[int]] = {}
    seen: set[str] = set()
    while time.monotonic() < deadline:
        sessions = _logind_sessions()
        holders = _drm_holders()
        # The same session and compositor on two polls in a row: one crashing
        # and started again by its display manager is no login screen.
        steady = {
            uid for uid, pids in holders.items() if pids & previous.get(uid, set())
        }
        previous = holders
        lasting = [s for s in sessions or () if s.get("Id", "") in seen]
        seen = {s.get("Id", "") for s in sessions or ()}
        greeters = [s for s in sessions or () if s.get("Class") == "greeter"]
        if sessions is None:
            without_compositor_since = None
        elif visible_session(lasting, steady.__contains__):
            return None
        elif visible_session(greeters):
            # The greeter's session is there but its compositor is not.
            now = time.monotonic()
            without_compositor_since = without_compositor_since or now
            if now - without_compositor_since >= GREETER_GRACE:
                return "the login screen's compositor stopped"
        else:
            without_compositor_since = None
        time.sleep(DISPLAY_POLL)
    if _logind_sessions() is None:
        return None  # nothing known: never act on a failed query
    return f"no login screen or session appeared within {DISPLAY_TIMEOUT} s"


# Display managers whose login screen reads the software settings: Plasma
# Login and GDM through their accounts' user managers, SDDM through
# GreeterEnvironment, greetd through the login shell it starts the greeter in.
SAFE_VIDEO_DISPLAY_MANAGERS = frozenset(
    {"plasmalogin.service", "gdm.service", "sddm.service", "greetd.service"}
)
# Those whose login screen is a logind session. LXDM and SLiM open none until
# someone logs in: theirs cannot be told from a black screen.
WATCHED_DISPLAY_MANAGERS = SAFE_VIDEO_DISPLAY_MANAGERS | {"lightdm.service"}


def display_check() -> int:
    """After the display manager starts: when no login screen nor session
    shows up, treat it as the black screen it is."""
    if DISPLAY_MANAGER.resolve().name not in WATCHED_DISPLAY_MANAGERS:
        return term.EXIT_OK
    cause = _wait_for_display()
    return term.EXIT_OK if cause is None else display_failed(cause)


def _restart_display_manager() -> None:
    term.run_shown(["systemctl", "reset-failed", "display-manager.service"])
    term.run_shown(["systemctl", "restart", "--no-block", "display-manager.service"])


# A display manager failing later than this is not a boot that never showed
# a screen: the session was up, leave the driver alone.
DISPLAY_FAILURE_WINDOW = 600  # seconds of uptime
LOCK = Path("/run/big-driver-manager/display.lock")


def _uptime() -> float:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def display_failed(cause: str = "the display manager failed") -> int:
    """The display did not come up, once per boot: where the display manager
    reads the software settings, start its login screen again drawn in
    software, the same for every GPU, with the driver left installed and
    loaded (NVIDIA's console keeps its modules in use); under LightDM the
    NVIDIA driver is blamed and nouveau takes the card."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    # display-check and display-failed may both fire: one at a time.
    with LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _display_failed_locked(cause)


def _display_failed_locked(cause: str) -> int:
    if _uptime() > DISPLAY_FAILURE_WINDOW:
        term.show_note(
            _(
                "The display manager failed long after boot, not while the driver started"
            )
        )
        return term.EXIT_OK
    # Decided before the lock, or by a unit's failure: a login screen or a
    # session may be up by now, and restarting would end that session.
    sessions = _logind_sessions()
    if sessions is None or visible_session(sessions, _drm_holders().__contains__):
        return term.EXIT_OK
    if DISPLAY_MANAGER.resolve().name in SAFE_VIDEO_DISPLAY_MANAGERS:
        if _nouveau_first(cause):
            return term.EXIT_OK
        return _safe_video(cause)
    # LightDM does not read the software settings: the NVIDIA driver alone is
    # blamed there, and nouveau takes over once per boot.
    if gpu_fallback.recorded() or not gpu_fallback.nvidia_in_use(pci.scan_pci()):
        return term.EXIT_OK
    return _nouveau_fallback(cause)


def _nouveau_first(cause: str) -> bool:
    """An NVIDIA driver without Wayland support (470xx) where no X11 session
    is installed starts no login screen, in software or not: nouveau gets the
    card first, once per boot. True once it drives it and the login screen
    starts again; otherwise the NVIDIA driver is loaded back and the caller
    goes on as for any other driver."""
    if gpu_fallback.recorded() or not gpu_fallback.nvidia_in_use(pci.scan_pci()):
        return False
    try:
        branch = nvidia_branches.installed_branch(pacman.installed_versions())
    except CommandError as error:
        term.show_error(str(error))
        return False
    if (
        not branch
        or nvidia_branches.BRANCHES[branch].wayland
        or not running_system.no_x11_session()
    ):
        return False
    reason = f"{cause} with the NVIDIA driver"
    if not gpu_fallback.fall_back(reason):
        return False
    devices = pci.scan_pci()
    if not gpu_fallback.nouveau_drives(devices):
        _load_nvidia_back()
        return False
    _restart_without_nvidia(reason, devices)
    return True


def _load_nvidia_back() -> None:
    """After ``fall_back`` left the card without a driver: no block stays, which
    would refuse this modprobe and leave the later boots without one too."""
    term.show_error(_("nouveau did not take the NVIDIA GPU."))
    if (Path("/") / gpu_fallback.PERSIST_MODPROBE).exists():
        initramfs.owe_rebuild()
    try:
        gpu_fallback.lift_persisted(Path("/"))
    except OSError as error:
        term.show_error(str(error))
    term.run_shown(["modprobe", "-r", "nouveau"])
    term.run_shown(["modprobe", "nvidia_drm"])
    gpu_fallback.settle()


def _persist_nouveau(reason: str) -> bool:
    """The next boots keep NVIDIA out; False when that could not be written."""
    try:
        written = gpu_fallback.persist(Path("/"), reason)
    except OSError as error:
        term.show_error(str(error))
        return False
    for relative in written:
        term.show(term.info(_("Wrote {}").format(f"/{relative}")))
    return True


def _restart_without_nvidia(reason: str, devices: list[pci.PciDevice]) -> None:
    """After ``fall_back``, with *devices* as it left them: the login screen
    starts again, and outside live media the next boots keep NVIDIA out."""
    persisted = not running_system.LIVE_MARKER.exists() and _persist_nouveau(reason)
    gpu_fallback.hide_unused_nvidia_vulkan(devices)
    _restart_display_manager()
    if persisted:
        initramfs.rebuild(
            True,
            failure=_(
                "Rebuilding the initramfs failed; the next boot may load NVIDIA again."
            ),
        )


def _safe_video(cause: str) -> int:
    """Start the login screen again with Mesa drawing in software, once per boot."""
    if safe_video.SETTINGS.exists():
        term.show_error(
            _(
                "The login screen did not come up in software rendering either; "
                "not restarting it again."
            )
        )
        # Remembered before it was known to work: the next boots try the
        # hardware driver again instead of software that fails too.
        safe_video.forget(Path("/"))
        return term.EXIT_FAILED
    sddm = None
    if DISPLAY_MANAGER.resolve().name == "sddm.service":
        sddm = safe_video.sddm_greeter_config()
        if sddm is None:
            term.show_error(
                _(
                    "A file SDDM reads after the software settings sets GreeterEnvironment; "
                    "SDDM's login screen keeps the hardware driver."
                )
            )
            return term.EXIT_FAILED
    safe_video.enable(cause, sddm=sddm)
    # The next boots with these same kernel, Mesa and NVIDIA versions start in
    # software straight away; an update of any of them tries the driver again.
    # Not from live media, whose state the installed system could inherit.
    if not running_system.LIVE_MARKER.exists():
        term.run_shown([str(SAFE_VIDEO_VERSIONS), "remember"])
    term.show(term.step(_("Restarting the login screen with software rendering")))
    _restart_display_manager()
    return term.EXIT_OK


def _nouveau_fallback(cause: str) -> int:
    persisted_before = gpu_fallback.persisted_reason(Path("/"))
    reason = f"{cause} with the NVIDIA driver"
    if not gpu_fallback.fall_back(reason):
        return term.EXIT_FAILED
    devices = pci.scan_pci()
    if not gpu_fallback.nvidia_in_use(devices):
        if gpu_fallback.nouveau_drives(devices) or gpu_fallback.has_screen(devices):
            _restart_without_nvidia(reason, devices)
            return term.EXIT_OK
        _load_nvidia_back()
        return term.EXIT_FAILED
    if running_system.LIVE_MARKER.exists():
        term.show_error(
            _(
                "The NVIDIA modules could not be unloaded; restart and choose "
                "the boot entry without proprietary drivers."
            )
        )
        return term.EXIT_FAILED
    if not _persist_nouveau(reason):
        return term.EXIT_FAILED
    failure = _("Rebuilding the initramfs failed; not restarting into the same state.")
    if persisted_before:
        failure = _(
            "The NVIDIA driver still loads after it was blocked; not restarting "
            "again. Rebuild the initramfs (mkinitcpio -P) or remove the driver "
            "from a text console."
        )
        # This boot already ran under the fallback and NVIDIA still came up.
        # Unless an owed rebuild explains it, restarting again would loop.
        if not initramfs.REBUILD_OWED.exists():
            term.show_error(failure)
            return term.EXIT_FAILED
    if not initramfs.rebuild(True, failure=failure):
        return term.EXIT_FAILED
    term.show(term.step(_("Restarting once to start with nouveau")))
    term.run_shown(["systemctl", "reboot"])
    return term.EXIT_OK
