"""What mhwd's NVIDIA profiles left in the system files."""

import os
import re
import shutil
from collections.abc import Collection
from pathlib import Path

from core import system_files

# What mhwd's NVIDIA profiles (video-nvidia*, video-hybrid-*-nvidia-*) and
# mhwd-gpu --setmod nvidia write besides their packages. Their post_remove
# undoes it, which a pacman removal of the packages never runs; left behind,
# mhwd-gpu.conf keeps nouveau and drm blacklisted and no driver takes the card.
PROFILES = "var/lib/mhwd/local/pci"
NVIDIA_FILES = (
    "etc/X11/mhwd.d/nvidia.conf",
    "etc/udev/rules.d/90-mhwd-prime-powermanagement.rules",
    "etc/modprobe.d/mhwd-nvidia.conf",
    "etc/modprobe.d/mhwd-bbswitch.conf",
)
XORG_LINK = "etc/X11/xorg.conf.d/90-mhwd.conf"
NVIDIA_LINES = {
    "etc/modprobe.d/mhwd-gpu.conf": (
        "blacklist nouveau",
        "blacklist ttm",
        "blacklist drm_kms_helper",
        "blacklist drm",
        "options nvidia",
    ),
    "etc/modules-load.d/mhwd-gpu.conf": ("nvidia",),
}
_NVIDIA_USERSPACE = re.compile(r"nvidia(-\d+xx)?-utils")
# mhwd's driver for the GTX 400 and 500, which this program does not install.
UTILS_390XX = "nvidia-390xx-utils"
_MODULE_390XX = re.compile(r"linux.*-nvidia-390xx|nvidia-390xx-dkms")


def _in_use(utils: str, installed: Collection[str]) -> bool:
    """A kernel update may drop the 390xx module and leave its userspace,
    which drives nothing alone."""
    if utils != UTILS_390XX:
        return True
    return any(_MODULE_390XX.fullmatch(name) for name in installed)


def clear_nvidia(root: Path, installed: Collection[str]) -> list[str]:
    """Undo what mhwd's NVIDIA profiles set up, as their post_remove does, and
    drop their records, once no NVIDIA driver is installed. Returns the files
    changed or removed."""
    if any(
        _NVIDIA_USERSPACE.fullmatch(name) and _in_use(name, installed)
        for name in installed
    ):
        return []
    pattern = system_files.in_root(root, f"{PROFILES}/video-*nvidia*")
    profiles = sorted(p for p in pattern.parent.glob(pattern.name) if p.is_dir())
    if not profiles:
        return []
    changed = system_files.remove_files(root, list(NVIDIA_FILES))
    link = system_files.in_root(root, XORG_LINK)
    if link.is_symlink() and os.readlink(link).endswith("/mhwd.d/nvidia.conf"):
        link.unlink()
        changed.append(XORG_LINK)
    for relative, prefixes in NVIDIA_LINES.items():
        source = system_files.in_root(root, relative, follow=True)
        if not source.is_file():
            continue
        text = source.read_bytes().decode("utf-8", "surrogateescape")
        lines = text.splitlines(keepends=True)
        kept = [line for line in lines if not line.startswith(prefixes)]
        if kept != lines:
            target = system_files.in_root(root, relative)
            system_files.write_atomically(target, "".join(kept))
            changed.append(relative)
    for profile in profiles:
        shutil.rmtree(profile)
        changed.append(str(profile.relative_to(root)))
    return changed
