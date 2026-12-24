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

import os
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from core.gpu import (
    VENDOR_NVIDIA,
    PciDevice,
    display_devices,
    remove_files,
    write_atomically,
)

MARKER = Path("/run/big-driver-manager/nvidia-fallback")
NVIDIA_MODULES = ("nvidia_drm", "nvidia_uvm", "nvidia_modeset", "nvidia")
PCI_DEVICES = Path("/sys/bus/pci/devices")
NVIDIA_DRM_MODESET = Path("/sys/module/nvidia_drm/parameters/modeset")


def undriven_nvidia(
    devices: list[PciDevice],
    pci_devices: Path | None = None,
    modeset: Path | None = None,
) -> list[PciDevice]:
    """NVIDIA display controllers no driver drives: none bound at all, or
    nvidia bound without the DRM device nvidia_drm creates with modesetting
    on. The module then started without the GPU, typically because the GPU
    firmware, shipped with the userspace, is another version.

    A card on nouveau is not a failure: the proprietary driver was installed
    on a running system and takes over at the next boot.
    """
    pci_devices = pci_devices or PCI_DEVICES
    try:
        modesetting = (modeset or NVIDIA_DRM_MODESET).read_text(
            encoding="ascii"
        ).strip() == "Y"
    except OSError:
        modesetting = False
    return [
        d
        for d in display_devices(devices)
        if d.vendor == VENDOR_NVIDIA
        and (
            d.driver is None
            or (
                d.driver == "nvidia"
                and modesetting
                and not any((pci_devices / d.slot / "drm").glob("card*"))
            )
        )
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
    on purpose, no failure to fall back from."""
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


# For this boot's sessions, read by the user environment generator and
# /etc/profile.d like the safe video settings.
NVIDIA_VULKAN_ENV = Path("/run/big-driver-manager/nvidia-vulkan.env")
NVIDIA_ICD = Path("/usr/share/vulkan/icd.d/nvidia_icd.json")


def hide_unused_nvidia_vulkan(
    devices: list[PciDevice], env: Path | None = None, icd: Path | None = None
) -> bool:
    """Hide NVIDIA's Vulkan driver from this boot's sessions when no NVIDIA
    card is on the nvidia module (nouveau took it, the module did not load).
    Without its module that driver opens the X display; on nouveau, whose
    OpenGL is zink on Vulkan, Xwayland then waits on itself while starting,
    and every program that draws waits on Xwayland. True when hidden."""
    env = env or NVIDIA_VULKAN_ENV
    if not (icd or NVIDIA_ICD).exists() or nvidia_in_use(devices):
        env.unlink(missing_ok=True)
        return False
    write_atomically(
        env,
        "# Written by big-driver-manager-cli: no GPU on the nvidia module\n"
        "VK_LOADER_DRIVERS_DISABLE=nvidia_icd.json\n",
    )
    return True


def nouveau_drives(devices: list[PciDevice]) -> bool:
    """Every NVIDIA display controller is bound to nouveau, which binds only
    with modesetting on."""
    cards = [d for d in display_devices(devices) if d.vendor == VENDOR_NVIDIA]
    return bool(cards) and all(d.driver == "nouveau" for d in cards)


def has_screen(devices: list[PciDevice]) -> bool:
    """A monitor is connected to a display controller with a driver."""
    for d in display_devices(devices):
        for status in (PCI_DEVICES / d.slot / "drm").glob("card*/card*-*/status"):
            try:
                if status.read_text(encoding="ascii").strip() == "connected":
                    return True
            except OSError:
                continue  # the connector left with its driver meanwhile
    return False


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


# What is wrong with the video this boot, told to the person after login.

NVIDIA_GLCORE = "libnvidia-glcore.so."
LIBRARIES = Path("/usr/lib")
DRM_CARDS = Path("/sys/class/drm")
FIRMWARE_FRAMEBUFFERS = frozenset(
    {"simple-framebuffer", "efi-framebuffer", "vesa-framebuffer", "of-display"}
)


def nvidia_versions(libraries: Path = LIBRARIES) -> tuple[str | None, str | None]:
    """The version of the NVIDIA kernel module modprobe would load, not the
    loaded one a package update replaces at the restart, and the NVIDIA
    userspace's, from libnvidia-glcore's name. None for one that is not
    there. OSError or TimeoutExpired when modinfo cannot tell."""
    result = subprocess.run(
        ["modinfo", "-F", "version", "nvidia"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    module = None
    if result.returncode == 0:
        module = result.stdout.strip() or None
    found = sorted(libraries.glob(NVIDIA_GLCORE + "*"))
    userspace = found[-1].name.removeprefix(NVIDIA_GLCORE) if found else None
    return module, userspace


def nvidia_firmware_missing(libraries: Path = LIBRARIES) -> bool:
    """A GPU firmware file the NVIDIA userspace package installed is gone: the
    open module, and the proprietary one on recent cards, cannot start the
    GPU without it. False when pacman cannot tell."""
    found = sorted(libraries.glob(NVIDIA_GLCORE + "*"))
    if not found:
        return False
    try:
        owner = subprocess.run(
            ["pacman", "-Qqo", str(found[-1])],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout.strip()
        if not owner:
            return False
        files = subprocess.run(
            ["pacman", "-Qlq", owner],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        ).stdout.splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(
        "/lib/firmware/nvidia/" in f and not f.endswith("/") and not Path(f).exists()
        for f in files
    )


# Where modprobe reads options: the first two are the administrator's, the
# others belong to packages.
MODPROBE_DIRS = (Path("/etc/modprobe.d"), Path("/run/modprobe.d"))
MODPROBE_PACKAGE_DIRS = (Path("/usr/lib/modprobe.d"), Path("/lib/modprobe.d"))


def _is_false(value: str) -> bool:
    """A kernel boolean parameter's false spellings (kstrtobool)."""
    return value.lower() == "off" or value[:1] in ("0", "n", "N", "f", "F")


class ModesetSource(NamedTuple):
    """A setting that turns NVIDIA modesetting off: a modprobe.d directive,
    from *line* over *lines* physical lines (*text*, joined by newlines), or a
    kernel command line argument (path None, line 0)."""

    path: Path | None
    line: int
    text: str
    lines: int = 1


def editable(source: ModesetSource) -> bool:
    """The administrator's own modprobe.d file, which turn_modeset_on may
    change; a kernel argument or a package's file is only named."""
    return (
        source.path is not None
        and source.path.parent in MODPROBE_DIRS
        and not source.path.is_symlink()
    )


def _modeset_off(words: list[str]) -> bool:
    return (
        len(words) > 2
        and words[0] == "options"
        and words[1].replace("-", "_") == "nvidia_drm"
        and any(
            w.partition("=")[0] == "modeset" and _is_false(w.partition("=")[2])
            for w in words[2:]
        )
    )


def _directives(lines: list[str]) -> list[tuple[int, int, str]]:
    """modprobe.d's logical lines as kmod reads them, a line ending in a
    backslash joined with the next, the two characters between them dropped:
    (first line number, line count, text)."""
    found = []
    start, parts = 1, []
    for number, line in enumerate(lines, 1):
        parts.append(line.removesuffix("\\"))
        if not line.endswith("\\"):
            found.append((start, len(parts), "".join(parts)))
            start, parts = number + 1, []
    if parts:
        found.append((start, len(parts), "".join(parts)))
    return found


def modeset_off_sources(
    cmdline: list[str], directories: tuple[Path, ...] | None = None
) -> list[ModesetSource]:
    """Every setting that turns nvidia_drm's modesetting off. Without it the
    NVIDIA card that shows the screen draws nothing in a Wayland session: the
    session falls back to the firmware's framebuffer, in software."""
    sources = [
        ModesetSource(None, 0, argument)
        for argument in cmdline
        if argument.partition("=")[0] in ("nvidia_drm.modeset", "nvidia-drm.modeset")
        and _is_false(argument.partition("=")[2])
    ]
    # kmod reads one file per name, from the first directory that has it.
    seen = set()
    for directory in directories or (*MODPROBE_DIRS, *MODPROBE_PACKAGE_DIRS):
        for path in sorted(directory.glob("*.conf")):
            if path.name in seen:
                continue
            seen.add(path.name)
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeDecodeError):
                continue
            sources += [
                ModesetSource(
                    path, start, "\n".join(lines[start - 1 : start - 1 + count]), count
                )
                for start, count, text in _directives(lines)
                if _modeset_off(text.split("#", 1)[0].split())
            ]
    return sources


def turn_modeset_on(sources: list[ModesetSource]) -> list[Path]:
    """Comment out each editable source's lines; the directive's other options
    stay, on a line of their own. Each file is kept as it was beside it, under
    a name modprobe does not read and that replaces no earlier copy, with the
    file's mode. Returns the copies. ValueError for a source that is not
    editable or a file that changed since it was read."""
    by_file: dict[Path, list[ModesetSource]] = {}
    for source in sources:
        if not editable(source):
            raise ValueError(
                f"{source.path or source.text} is not the administrator's file"
            )
        by_file.setdefault(source.path, []).append(source)
    copies = []
    for path, found in by_file.items():
        # As written, line endings included: only the found lines change.
        with path.open(encoding="utf-8", newline="") as handle:
            content = handle.read()
        mode = stat.S_IMODE(path.stat().st_mode)
        lines = content.splitlines(keepends=True)
        for source in found:
            first = source.line - 1
            block = lines[first : first + source.lines]
            texts = [line.rstrip("\r\n") for line in block]
            if source.line < 1 or "\n".join(texts) != source.text:
                raise ValueError(f"{path} changed since it was read")
            directive = "".join(text.removesuffix("\\") for text in texts)
            words = directive.split("#", 1)[0].split()
            kept = [w for w in words[2:] if w.partition("=")[0] != "modeset"]
            ending = block[-1][len(texts[-1]) :] or "\n"
            edited = "".join(
                "# " + text + (line[len(text) :] or "\n")
                for text, line in zip(texts, block, strict=True)
            )
            if kept:
                edited += " ".join(words[:2] + kept) + ending
            # One slot per physical line keeps the next sources' numbers.
            lines[first : first + source.lines] = [edited] + [""] * (source.lines - 1)
        copy = path.with_name(path.name + ".bak")
        number = 1
        while copy.exists():
            copy = path.with_name(f"{path.name}.bak{number}")
            number += 1
        write_atomically(copy, content, mode)
        write_atomically(path, "".join(lines), mode)
        copies.append(copy)
    return copies


def firmware_only(drm_cards: Path = DRM_CARDS) -> bool:
    """Every DRM card is a firmware framebuffer: no GPU driver loaded."""
    drivers = [
        card.joinpath("device", "driver").resolve().name
        for card in drm_cards.glob("card[0-9]*")
        if "-" not in card.name  # connectors, such as card0-HDMI-A-1
    ]
    return bool(drivers) and all(d in FIRMWARE_FRAMEBUFFERS for d in drivers)


def _screen_without_modeset(
    devices: list[PciDevice],
    modeset: Path | None,
    wayland: bool | None,
    cmdline: list[str],
) -> bool:
    """In a Wayland session, the NVIDIA card that shows the screen runs
    without nvidia_drm's modesetting. A hybrid machine shows the screen on
    its integrated GPU, which needs nothing from nvidia_drm."""
    if wayland is None:
        wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
    shows_screen = any(
        d.vendor == VENDOR_NVIDIA and d.driver == "nvidia" and d.boot_vga
        for d in display_devices(devices)
    )
    if not (wayland and shows_screen):
        return False
    try:
        value = (modeset or NVIDIA_DRM_MODESET).read_text(encoding="ascii").strip()
    except OSError:
        # Only root reads the parameter on some driver branches: the
        # settings that turn it off tell instead.
        return bool(modeset_off_sources(cmdline))
    return bool(value) and _is_false(value)


def video_problem(
    devices: list[PciDevice],
    versions: tuple[str | None, str | None] | None = None,
    marker: Path | None = None,
    safe_video: Path | None = None,
    drm_cards: Path = DRM_CARDS,
    firmware_missing: bool | None = None,
    modeset: Path | None = None,
    wayland: bool | None = None,
    root: Path = Path("/"),
    cmdline: list[str] | None = None,
) -> str | None:
    """What is wrong with the video this boot, most specific first, or None:

    nvidia-module-missing    no NVIDIA module for the running kernel
    nvidia-version-mismatch  the module and the userspace of other versions
    nvidia-firmware-missing  given up this boot, its GPU firmware files gone
    nvidia-failed            the NVIDIA driver given up this boot otherwise
    nvidia-modeset-off       in a Wayland session, the NVIDIA card that shows
                             the screen without modesetting (modeset_off_sources
                             says why); Xorg draws without it, SLI Mosaic needs
                             it off
    safe-video               the screen drawn in software this boot
    no-driver                only the firmware's framebuffer

    The NVIDIA ones need an NVIDIA card and its userspace installed.
    """
    nvidia_card = any(d.vendor == VENDOR_NVIDIA for d in display_devices(devices))
    try:
        module, userspace = (
            (versions or nvidia_versions()) if nvidia_card else (None, None)
        )
    except (OSError, subprocess.TimeoutExpired):
        module = userspace = None  # modinfo could not tell: nothing to name

    if nvidia_card and userspace:
        if module is None:
            return "nvidia-module-missing"
        if module != userspace:
            return "nvidia-version-mismatch"
        # Given up this boot, or on every boot since the fallback was kept,
        # unless the NVIDIA driver took the card back.
        given_up = (
            recorded(marker) is not None or persisted_reason(root) is not None
        ) and not nvidia_in_use(devices)
        if given_up:
            if firmware_missing is None:
                firmware_missing = nvidia_firmware_missing()
            return "nvidia-firmware-missing" if firmware_missing else "nvidia-failed"
        if _screen_without_modeset(devices, modeset, wayland, cmdline or []):
            return "nvidia-modeset-off"
    if (safe_video or SAFE_VIDEO).exists():
        return "safe-video"
    if firmware_only(drm_cards):
        return "no-driver"
    return None
