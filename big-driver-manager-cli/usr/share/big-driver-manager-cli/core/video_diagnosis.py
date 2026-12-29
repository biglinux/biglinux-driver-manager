"""What is wrong with the video this boot, and how it is told after login."""

from __future__ import annotations

import os
import platform
import subprocess
from pathlib import Path

from core import gpu_fallback, nvidia_modeset, pacman, safe_video
from core.i18n import N_, _
from core.kernel_packages import MODULES_DIR
from core.pci import PciDevice, nvidia_gpus
from core.subprocess_env import CommandError

NVIDIA_GLCORE = "libnvidia-glcore.so."
LIBRARIES = Path("/usr/lib")
DRM_CARDS = Path("/sys/class/drm")
FIRMWARE_FRAMEBUFFERS = frozenset(
    {"simple-framebuffer", "efi-framebuffer", "vesa-framebuffer", "of-display"}
)


def nvidia_versions(
    libraries: Path = LIBRARIES, modules: Path = MODULES_DIR
) -> tuple[str | None, str | None]:
    """The version of the NVIDIA kernel module modprobe would load, not the
    loaded one a package update replaces at the restart, and the NVIDIA
    userspace's, from libnvidia-glcore's name. None for one that is not
    there. OSError or TimeoutExpired when modinfo cannot tell, as after an
    update that replaced the running kernel: its modules are gone until the
    restart, whatever the next boot finds."""
    modules.joinpath(platform.release(), "modules.dep").stat()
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
        owner = pacman.file_owner(found[-1])
        files = pacman.package_files(owner) if owner else []
    except CommandError:
        return False
    return any(
        "/lib/firmware/nvidia/" in f and not f.endswith("/") and not Path(f).exists()
        for f in files
    )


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
        d.driver == "nvidia" and d.boot_vga for d in nvidia_gpus(devices)
    )
    if not (wayland and shows_screen):
        return False
    try:
        value = (
            (modeset or nvidia_modeset.PARAMETER).read_text(encoding="ascii").strip()
        )
    except OSError:
        # Only root reads the parameter on some driver branches: the
        # settings that turn it off tell instead.
        return bool(nvidia_modeset.off_sources(cmdline))
    return bool(value) and nvidia_modeset.is_false(value)


def video_problem(
    devices: list[PciDevice],
    versions: tuple[str | None, str | None] | None = None,
    marker: Path | None = None,
    software: Path | None = None,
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
                             the screen without modesetting (nvidia_modeset.off_sources
                             says why); Xorg draws without it, SLI Mosaic needs
                             it off
    safe-video               the screen drawn in software this boot
    no-driver                only the firmware's framebuffer

    The NVIDIA ones need an NVIDIA card and its userspace installed.
    """
    nvidia_card = bool(nvidia_gpus(devices))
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
            gpu_fallback.recorded(marker) is not None
            or gpu_fallback.persisted_reason(root) is not None
        ) and not gpu_fallback.nvidia_in_use(devices)
        if given_up:
            if firmware_missing is None:
                firmware_missing = nvidia_firmware_missing()
            return "nvidia-firmware-missing" if firmware_missing else "nvidia-failed"
        if _screen_without_modeset(devices, modeset, wayland, cmdline or []):
            return "nvidia-modeset-off"
    if (software or safe_video.SETTINGS).exists():
        return "safe-video"
    if firmware_only(drm_cards):
        return "no-driver"
    return None


# video_problem's answers, as the person reads them.
PROBLEM_TEXT = {
    "nvidia-module-missing": (
        N_("NVIDIA driver did not start"),
        N_(
            "The running kernel has no NVIDIA driver module, so the NVIDIA card "
            "works without its driver. Repair the driver to install it."
        ),
    ),
    "nvidia-version-mismatch": (
        N_("NVIDIA driver did not start"),
        N_(
            "The NVIDIA driver module and its libraries are different versions, as "
            "happens after an interrupted update. Repair the driver to install "
            "matching ones."
        ),
    ),
    "nvidia-firmware-missing": (
        N_("NVIDIA driver did not start"),
        N_(
            "Files of the NVIDIA driver's GPU firmware are missing, as happens after "
            "a broken update. Repair the driver to install them again."
        ),
    ),
    "nvidia-modeset-off": (
        N_("NVIDIA driver without display control"),
        N_(
            "A setting turns the NVIDIA driver's mode setting off, so the screen "
            "is drawn without acceleration, at the resolution the computer starts "
            "with. Repairing undoes that setting."
        ),
    ),
    "nvidia-failed": (
        N_("NVIDIA driver did not start"),
        N_(
            "The NVIDIA driver did not start on this boot. Repairing installs the "
            "driver this card needs again; a restart shows whether it starts."
        ),
    ),
    "safe-video": (
        N_("Video in safe mode"),
        N_(
            "The graphics driver did not start, so the screen is drawn without "
            "acceleration and may be slow. Use the Driver Manager to fix it."
        ),
    ),
    "no-driver": (
        N_("No graphics driver"),
        N_(
            "No graphics driver is loaded: the screen uses the computer's basic "
            "video, with a fixed resolution and no acceleration. Use the Driver "
            "Manager to install one."
        ),
    ),
}


def problem_text(problem: str) -> tuple[str, str]:
    """Title and explanation of a video_problem answer."""
    title, body = PROBLEM_TEXT[problem]
    return _(title), _(body)
