"""What this boot is: live media or not, a chroot or not, and what the kernel
command line asks for."""

import subprocess
from pathlib import Path

LIVE_MARKER = Path("/livefs-pkgs.txt")
# The live medium's marker seen from a chroot it opened (the installer's
# target, a rescue chroot), through PID 1's root: readable by root only.
HOST_LIVE_MARKER = Path("/proc/1/root") / LIVE_MARKER.relative_to("/")
KERNEL_CMDLINE = Path("/proc/cmdline")


def cmdline_args(path: Path = KERNEL_CMDLINE) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return []


def cmdline_value(key: str, args: list[str]) -> str | None:
    values = [a.split("=", 1)[1] for a in args if a.startswith(key + "=")]
    return values[-1] if values else None


def in_chroot() -> bool:
    """True inside a chroot (an image build, a rescue or installer chroot),
    where /sys and /proc describe the host, not the system being changed."""
    try:
        result = subprocess.run(
            ["systemd-detect-virt", "--chroot"],
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        # Unknown is taken as the running system, the hook's usual target.
        return False
    return result.returncode == 0
