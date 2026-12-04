"""Fall back to nouveau, Mesa's NVIDIA driver, when the proprietary one fails.

When the proprietary driver does not come up -- the package failed to
install in the live session, or the module loads but leaves the card without
a driver (GSP firmware failure, unsupported chip, broken build) -- the
display manager starts on a card nobody drives: a black screen. Before the
display manager, the NVIDIA modules are unloaded and nouveau loaded instead.
Nothing is uninstalled: the failure may be this boot's only.

A card that has its driver but leaves the login screen black is not moved
to nouveau where the display manager reads the software settings (Plasma
Login, GDM, SDDM, greetd): the login screen is started again drawn in
software (Mesa's llvmpipe), which needs no module unloaded and works on every
GPU. Under the others the NVIDIA driver alone is blamed and nouveau takes the
card, for this boot and the next ones (``persist``). An NVIDIA driver without
Wayland support where no X11 session is installed gets nouveau first under
the former too; only when nouveau does not bind is it loaded back and the
login screen drawn in software.

nouveau can only come back if the kernel command line does not forbid it:
``module_blacklist=nouveau`` refuses every load, ``modprobe.blacklist=`` and
modprobe.d's ``blacklist`` only the automatic one, so an explicit
``modprobe nouveau`` still works.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from core.gpu import (
    VENDOR_NVIDIA,
    PciDevice,
    display_devices,
    remove_files,
    write_atomically,
)

MARKER = Path("/run/big-driver-manager/nvidia-fallback")
NVIDIA_MODULES = ("nvidia_drm", "nvidia_uvm", "nvidia_modeset", "nvidia")


def driverless_nvidia(devices: list[PciDevice]) -> list[PciDevice]:
    """NVIDIA display controllers with no driver at all.

    A card on nouveau is not a failure: the proprietary driver was installed
    on a running system and takes over at the next boot.
    """
    return [
        d
        for d in display_devices(devices)
        if d.vendor == VENDOR_NVIDIA and d.driver is None
    ]


def _values(cmdline: list[str], key: str) -> list[str]:
    values: list[str] = []
    for argument in cmdline:
        if argument.startswith(key + "="):
            values += argument.split("=", 1)[1].split(",")
    return values


def nouveau_forbidden(cmdline: list[str]) -> bool:
    """module_blacklist=...nouveau... : the kernel refuses even an explicit load."""
    return "nouveau" in _values(cmdline, "module_blacklist")


def nvidia_forbidden(cmdline: list[str]) -> bool:
    """module_blacklist=...nvidia...: this boot runs without the NVIDIA driver
    on purpose (GRUB's Safe graphics entry), no failure to fall back from."""
    return "nvidia" in _values(cmdline, "module_blacklist")


def fallback_commands(cmdline: list[str]) -> list[list[str]]:
    """Unload the NVIDIA modules, then load nouveau with modesetting.

    nouveau.modeset=0 on the command line (BigLinux's menu) leaves nouveau
    loaded without KMS: it is reloaded with modeset=1, the option given to
    modprobe winning over the command line's.
    """
    commands = [["modprobe", "-r", *NVIDIA_MODULES]]
    if "nouveau.modeset=0" in cmdline:
        commands.append(["modprobe", "-r", "nouveau"])
        commands.append(["modprobe", "nouveau", "modeset=1"])
    else:
        commands.append(["modprobe", "nouveau"])
    return commands


def record(reason: str, marker: Path | None = None) -> None:
    """Leave the reason where the interface (and support) can find it."""
    marker = marker or MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(reason + "\n", encoding="utf-8")


def recorded(marker: Path | None = None) -> str | None:
    marker = marker or MARKER
    try:
        return marker.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# --------------------------------------------------------------------------
# Kept for the next boots when the display did not come up with the NVIDIA
# driver under a display manager that does not read the software settings
# --------------------------------------------------------------------------

# Cleared when the NVIDIA driver is installed, switched or removed again.
PERSIST_REASON = "var/lib/big-driver-manager/nvidia-fallback"
PERSIST_MODPROBE = "etc/modprobe.d/zz-big-driver-manager-nvidia-fallback.conf"
PERSIST_MODULES_LOAD = "etc/modules-load.d/big-driver-manager-nouveau.conf"

_PERSIST_HEADER = (
    "# Managed by big-driver-manager-cli: the display did not come up with the\n"
    "# NVIDIA driver, nouveau is used instead. Installing, switching or removing\n"
    "# the NVIDIA driver (big-driver-manager-cli gpu install/remove) clears it.\n"
)
PERSIST_MODPROBE_TEXT = _PERSIST_HEADER + "".join(
    f"blacklist {m}\ninstall {m} /bin/false\n" for m in NVIDIA_MODULES
)
# Explicit names load despite nvidia-utils' "blacklist nouveau" (aliases only).
PERSIST_MODULES_LOAD_TEXT = _PERSIST_HEADER + "nouveau\n"

GRAPHICAL_TYPES = frozenset({"x11", "wayland", "mir"})


def nvidia_in_use(devices: list[PciDevice]) -> bool:
    """An NVIDIA card is driven by the proprietary driver."""
    return any(
        d.vendor == VENDOR_NVIDIA and d.driver == "nvidia"
        for d in display_devices(devices)
    )


def nouveau_drives(devices: list[PciDevice]) -> bool:
    """Every NVIDIA display controller is bound to nouveau, which binds only
    with modesetting on."""
    cards = [d for d in display_devices(devices) if d.vendor == VENDOR_NVIDIA]
    return bool(cards) and all(d.driver == "nouveau" for d in cards)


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


def persist(root: Path, reason: str) -> list[str]:
    """Make the next boots use nouveau. Returns the files written."""
    written = []
    for relative, content in (
        (PERSIST_MODPROBE, PERSIST_MODPROBE_TEXT),
        (PERSIST_MODULES_LOAD, PERSIST_MODULES_LOAD_TEXT),
        (PERSIST_REASON, reason + "\n"),
    ):
        write_atomically(root / relative, content)
        written.append(relative)
    return written


def clear_persisted(root: Path) -> list[str]:
    """Give the NVIDIA driver its chance again. Returns the files removed."""
    removed = remove_files(
        root, [PERSIST_MODPROBE, PERSIST_MODULES_LOAD, PERSIST_REASON]
    )
    return removed + forget_safe_video(root)


def persisted_reason(root: Path) -> str | None:
    try:
        return (root / PERSIST_REASON).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


# --------------------------------------------------------------------------
# When the login screen does not come up with any driver: draw it in software
# --------------------------------------------------------------------------

# For this boot only. Every user manager started while it exists passes it to
# its services (a user environment generator): Plasma Login's and GDM's login
# screens and the sessions after them. Login shells read it too
# (/etc/profile.d), which is how greetd starts its greeter and sessions, and
# the Control Center's repair session, so the user reaches a working screen
# and can change the driver or the kernel.
SAFE_VIDEO = Path("/run/big-driver-manager/safe-video.env")
SAFE_VIDEO_TEXT = (
    "LIBGL_ALWAYS_SOFTWARE=1\n"
    # Mesa's EGL and GLX even where the NVIDIA driver is installed.
    "__EGL_VENDOR_LIBRARY_FILENAMES=/usr/share/glvnd/egl_vendor.d/50_mesa.json\n"
    "__GLX_VENDOR_LIBRARY_NAME=mesa\n"
    # Mesa's GBM too, in software: on a card the NVIDIA kernel driver holds,
    # libgbm loads NVIDIA's backend, which Mesa's EGL cannot use; elsewhere
    # GBM keeps the hardware driver, whose buffers Mutter then fails to lock
    # for a software-drawn frame. Mesa draws on the card's dumb buffers.
    "GBM_BACKEND=dri\n"
    "GBM_ALWAYS_SOFTWARE=1\n"
    # GTK draws with Vulkan by default, on the hardware driver.
    "GSK_RENDERER=gl\n"
)


# SDDM builds its greeter's environment from nothing but GreeterEnvironment,
# a key the last file setting it decides. /etc/sddm.conf.d holds a link to
# this file, which exists only for safe video, named to sort last there both
# by code point and by collation; /etc/sddm.conf is read after it.
SAFE_VIDEO_SDDM = SAFE_VIDEO.with_name("sddm.conf")
SDDM_SAFE_VIDEO_LINK = "zzz-big-driver-manager-safe-video.conf"
SDDM_CONFIG_DIRS = ("usr/lib/sddm/sddm.conf.d", "etc/sddm.conf.d")
SDDM_CONFIG = "etc/sddm.conf"


# Kept by /usr/lib/big-driver-manager/safe-video-versions for the next boots
# with the same versions; a driver installed or removed again gets its chance.
SAFE_VIDEO_REMEMBERED = (
    "var/lib/big-driver-manager/safe-video-versions",
    "var/lib/big-driver-manager/safe-video.env",
    "var/lib/big-driver-manager/sddm.conf",
)


def forget_safe_video(root: Path) -> list[str]:
    """The next boots try the hardware driver again. Returns the files removed."""
    return remove_files(root, list(SAFE_VIDEO_REMEMBERED))


def _sddm_greeter_environment(path: Path) -> list[str] | None:
    """GreeterEnvironment as one SDDM file sets it, None when it does not.
    SDDM reads its files as UTF-8, replacing what does not decode."""
    found = None
    section = "General"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.startswith("[") and line.endswith("]"):
            section = line[1:-1]
            continue
        name, separator, value = line.partition("=")
        if separator and section == "General" and name.strip() == "GreeterEnvironment":
            found = [e.strip() for e in value.split(",") if e.strip()]
    return found


def sddm_greeter_config(root: Path = Path("/")) -> str | None:
    """SDDM's settings for a login screen drawn in software: the
    GreeterEnvironment of the files SDDM reads before the link, in its order
    (each directory sorted, dotfiles skipped), with the software settings
    added. None when a file read after the link sets GreeterEnvironment,
    which would replace them."""
    before, after = [], []
    for directory in SDDM_CONFIG_DIRS:
        for path in sorted((root / directory).glob("[!.]*")):
            if path.name == SDDM_SAFE_VIDEO_LINK or not path.is_file():
                continue
            late = directory == "etc/sddm.conf.d" and path.name > SDDM_SAFE_VIDEO_LINK
            (after if late else before).append(path)
    after.append(root / SDDM_CONFIG)
    if any(p.is_file() and _sddm_greeter_environment(p) is not None for p in after):
        return None
    configured: list[str] = []
    for path in before:
        found = _sddm_greeter_environment(path)
        if found is not None:  # an empty value clears the list, as in SDDM
            configured = found
    software = SAFE_VIDEO_TEXT.splitlines()
    replaced = {e.partition("=")[0] for e in software}
    kept = [e for e in configured if e.partition("=")[0] not in replaced]
    return "[General]\nGreeterEnvironment=" + ",".join(kept + software) + "\n"


def enable_safe_video(
    reason: str, path: Path | None = None, sddm: str | None = None
) -> None:
    """Write this boot's software settings; ``sddm`` is SDDM's file, when SDDM
    is the display manager. The settings themselves come last: they mark the
    boot's one attempt."""
    path = path or SAFE_VIDEO
    if sddm is not None:
        write_atomically(path.parent / SAFE_VIDEO_SDDM.name, sddm)
    write_atomically(
        path, "# Written by big-driver-manager-cli: " + reason + "\n" + SAFE_VIDEO_TEXT
    )
