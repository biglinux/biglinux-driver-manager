"""Fall back to nouveau, Mesa's NVIDIA driver, when the proprietary one fails.

The package may fail to install in the live session, or its module may load
and leave the card without a driver (GSP firmware failure, unsupported chip,
broken build). The display manager would then start on a card nobody drives, a
black screen, so before it the NVIDIA modules are unloaded and nouveau loaded.
Nothing is uninstalled: the failure may be this boot's only.

nouveau can only come back if the kernel command line does not forbid it:
``module_blacklist=nouveau`` refuses every load, ``modprobe.blacklist=`` and
modprobe.d's ``blacklist`` only the automatic one, so an explicit
``modprobe nouveau`` still works.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from core import (
    initramfs,
    nvidia_branches,
    nvidia_modeset,
    pci,
    running_system,
    safe_video,
    term,
)
from core.i18n import _
from core.pci import PciDevice, display_devices, nvidia_gpus
from core.system_files import remove_files, write_atomically

MARKER = Path("/run/big-driver-manager/nvidia-fallback")
PCI_DEVICES = Path("/sys/bus/pci/devices")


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
        modesetting = (modeset or nvidia_modeset.PARAMETER).read_text(
            encoding="ascii"
        ).strip() == "Y"
    except OSError:
        modesetting = False
    return [
        d
        for d in nvidia_gpus(devices)
        if d.driver is None
        or (
            d.driver == "nvidia"
            and modesetting
            and not any((pci_devices / d.slot / "drm").glob("card*"))
        )
    ]


def fallback_commands(cmdline: list[str]) -> list[list[str]]:
    """Unload the NVIDIA modules, then load nouveau with modesetting.

    nouveau.modeset=0 on the command line (BigLinux's menu) leaves nouveau
    loaded without KMS: it is reloaded with modeset=1, the option given to
    modprobe winning over the command line's.
    """
    commands = [["modprobe", "-r", *nvidia_branches.KERNEL_MODULES]]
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


# For the next boots, under a display manager that does not read the software
# settings. Cleared when the NVIDIA driver is installed, switched or removed.
PERSIST_REASON = "var/lib/big-driver-manager/nvidia-fallback"
PERSIST_MODPROBE = "etc/modprobe.d/zz-big-driver-manager-nvidia-fallback.conf"
PERSIST_MODULES_LOAD = "etc/modules-load.d/big-driver-manager-nouveau.conf"

_PERSIST_HEADER = (
    "# Managed by big-driver-manager-cli: the display did not come up with the\n"
    "# NVIDIA driver, nouveau is used instead. Installing, switching or removing\n"
    "# the NVIDIA driver (big-driver-manager-cli gpu install/remove) clears it.\n"
)
PERSIST_MODPROBE_TEXT = _PERSIST_HEADER + nvidia_branches.MODULES_BLOCKED
# Explicit names load despite nvidia-utils' "blacklist nouveau" (aliases only).
PERSIST_MODULES_LOAD_TEXT = _PERSIST_HEADER + "nouveau\n"


def nvidia_in_use(devices: list[PciDevice]) -> bool:
    """An NVIDIA card is driven by the proprietary driver."""
    return any(d.driver == "nvidia" for d in nvidia_gpus(devices))


# For this boot's sessions, read by the user environment generator and
# /etc/profile.d like the safe video settings.
NVIDIA_VULKAN_ENV = Path("/run/big-driver-manager/nvidia-vulkan.env")
NVIDIA_ICD = Path("/usr/share/vulkan/icd.d/nvidia_icd.json")


def hide_unused_nvidia_vulkan(
    devices: list[PciDevice], env: Path | None = None, icd: Path | None = None
) -> None:
    """Hide NVIDIA's Vulkan driver from this boot's sessions when no NVIDIA
    card is on the nvidia module (nouveau took it, the module did not load).
    Without its module that driver opens the X display; on nouveau, whose
    OpenGL is zink on Vulkan, Xwayland then waits on itself while starting,
    and every program that draws waits on Xwayland. Never fatal: the display
    manager starts without the setting too."""
    env = env or NVIDIA_VULKAN_ENV
    hide = (icd or NVIDIA_ICD).exists() and not nvidia_in_use(devices)
    try:
        if hide:
            write_atomically(
                env,
                "# Written by big-driver-manager-cli: no GPU on the nvidia module\n"
                "VK_LOADER_DRIVERS_DISABLE=nvidia_icd.json\n",
            )
        else:
            env.unlink(missing_ok=True)
    except OSError as error:
        term.show_error(str(error))


def nouveau_drives(devices: list[PciDevice]) -> bool:
    """Every NVIDIA display controller is bound to nouveau, which binds only
    with modesetting on."""
    cards = nvidia_gpus(devices)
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
    return removed + safe_video.forget(root)


def persisted_reason(root: Path) -> str | None:
    try:
        return (root / PERSIST_REASON).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def settle() -> None:
    try:
        subprocess.run(["udevadm", "settle", "--timeout=15"], timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def fall_back(reason: str) -> bool:
    """Give the NVIDIA card to nouveau (Mesa) instead of a black screen."""
    cmdline = running_system.cmdline_args()
    if running_system.module_refused("nouveau", cmdline):
        term.show_error(
            _(
                "{}, and module_blacklist= on the kernel command line forbids "
                "nouveau: no driver for the NVIDIA GPU this boot"
            ).format(reason)
        )
        return False
    term.show_error(
        _("{}: falling back to nouveau, the open source NVIDIA driver").format(reason)
    )
    # Before the work: the boot unit's time limit may stop it halfway.
    try:
        record(reason)
    except OSError:
        pass
    for cmd in fallback_commands(cmdline):
        term.run_shown(cmd)
    settle()
    return True


def failed_nvidia(branch: str | None) -> list[PciDevice]:
    """The NVIDIA cards the installed branch failed to drive. While the driver
    has another card, one the branch does not support is no failure: nouveau
    would take the working card too."""
    devices = pci.scan_pci()
    undriven = undriven_nvidia(devices)
    if not undriven or not nvidia_in_use(devices):
        return undriven
    chips = nvidia_branches.load_supported_gpus()
    return [
        d for d in undriven if d.driver or nvidia_branches.supports(branch, d, chips)
    ]


def verify_nvidia(branch: str) -> bool:
    """True when the installed NVIDIA branch drives its cards; otherwise fall
    back."""
    settle()
    broken = failed_nvidia(branch)
    # Refused on the command line, it stayed out on purpose.
    refused = running_system.module_refused("nvidia", running_system.cmdline_args())
    if not broken or refused:
        return True
    slots = ", ".join(d.slot for d in broken)
    fall_back(f"the NVIDIA driver did not take the GPU ({slots})")
    return False


def lift_persisted(root: Path) -> bool:
    """True when the initramfs still holds the block it removes from *root*."""
    cleared = clear_persisted(root)
    for relative in cleared:
        term.show(term.info(_("Removed {}").format(root / relative)))
    # Only the module blacklist reaches the initramfs, not the safe-video memory.
    return any(r not in safe_video.REMEMBERED for r in cleared)


def let_nvidia_try_again(root: Path) -> bool:
    """The NVIDIA driver was installed again: let it try at the next boot.
    False when the initramfs that still blocks it could not be rebuilt."""
    in_initramfs = lift_persisted(root)
    if running_system.LIVE_MARKER.exists():
        return True
    return initramfs.rebuild(in_initramfs, root)
