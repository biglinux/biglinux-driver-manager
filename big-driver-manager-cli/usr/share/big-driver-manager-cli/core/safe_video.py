"""Safe video: this boot's sessions drawn in software (Mesa's llvmpipe), which
works on every GPU and needs no module unloaded."""

from __future__ import annotations

from pathlib import Path

from core.system_files import remove_files, write_atomically

# For this boot only. Every user manager started while it exists passes it to
# its services (a user environment generator): Plasma Login's and GDM's login
# screens and the sessions after them. Login shells read it too
# (/etc/profile.d), which is how greetd starts its greeter and sessions, and
# the Control Center's repair session, so the user reaches a working screen
# and can change the driver or the kernel.
SETTINGS = Path("/run/big-driver-manager/safe-video.env")
SETTINGS_TEXT = (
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
SDDM_SETTINGS = SETTINGS.with_name("sddm.conf")
SDDM_LINK = "zzz-big-driver-manager-safe-video.conf"
SDDM_CONFIG_DIRS = ("usr/lib/sddm/sddm.conf.d", "etc/sddm.conf.d")
SDDM_CONFIG = "etc/sddm.conf"

# Kept by /usr/lib/big-driver-manager/safe-video-versions for the next boots
# with the same versions; a driver installed or removed again gets its chance.
REMEMBERED = (
    "var/lib/big-driver-manager/safe-video-versions",
    "var/lib/big-driver-manager/safe-video.env",
    "var/lib/big-driver-manager/sddm.conf",
)


def forget(root: Path) -> list[str]:
    """The next boots try the hardware driver again. Returns the files removed."""
    return remove_files(root, list(REMEMBERED))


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
            if path.name == SDDM_LINK or not path.is_file():
                continue
            late = directory == "etc/sddm.conf.d" and path.name > SDDM_LINK
            (after if late else before).append(path)
    after.append(root / SDDM_CONFIG)
    if any(p.is_file() and _sddm_greeter_environment(p) is not None for p in after):
        return None
    configured: list[str] = []
    for path in before:
        found = _sddm_greeter_environment(path)
        if found is not None:  # an empty value clears the list, as in SDDM
            configured = found
    software = SETTINGS_TEXT.splitlines()
    replaced = {e.partition("=")[0] for e in software}
    kept = [e for e in configured if e.partition("=")[0] not in replaced]
    return "[General]\nGreeterEnvironment=" + ",".join(kept + software) + "\n"


def enable(reason: str, path: Path | None = None, sddm: str | None = None) -> None:
    """Write this boot's software settings; ``sddm`` is SDDM's file, when SDDM
    is the display manager. The settings themselves come last: they mark the
    boot's one attempt."""
    path = path or SETTINGS
    if sddm is not None:
        write_atomically(path.parent / SDDM_SETTINGS.name, sddm)
    write_atomically(
        path, "# Written by big-driver-manager-cli: " + reason + "\n" + SETTINGS_TEXT
    )
