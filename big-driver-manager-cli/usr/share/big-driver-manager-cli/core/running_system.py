"""What this boot is: live media or not, a chroot or not, and what the kernel
command line asks for."""

import os
import subprocess
from pathlib import Path


def overridable(variable: str, path: str) -> Path:
    """*path*, or the one a test names in *variable*: only with BDM_TEST=1,
    since it changes what gets installed as root."""
    if os.environ.get("BDM_TEST") == "1":
        path = os.environ.get(variable) or path
    return Path(path)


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


def module_refused(name: str, cmdline: list[str]) -> bool:
    """module_blacklist= names the module: the kernel refuses even an explicit
    load, unlike modprobe.blacklist= and modprobe.d's blacklist."""
    return any(
        name in argument.partition("=")[2].split(",")
        for argument in cmdline
        if argument.startswith("module_blacklist=")
    )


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


def detect_virtualization() -> str | None:
    """systemd-detect-virt's answer for a VM ("oracle", "vmware", "kvm"...)."""
    try:
        result = subprocess.run(
            ["systemd-detect-virt", "--vm"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    answer = result.stdout.strip()
    return answer if result.returncode == 0 and answer and answer != "none" else None


def no_x11_session(root: Path = Path("/")) -> bool:
    """The installed desktops offer Wayland sessions only (Plasma 6.8 and
    GNOME 50 dropped their X11 ones): a driver without Wayland support leaves
    no session to start."""

    def sessions(kind: str) -> bool:
        # The display managers' default data directories; a dangling link
        # starts nothing.
        return any(
            entry.is_file()
            for share in ("usr/local/share", "usr/share")
            for entry in (root / share / kind).glob("*.desktop")
        )

    return sessions("wayland-sessions") and not sessions("xsessions")
