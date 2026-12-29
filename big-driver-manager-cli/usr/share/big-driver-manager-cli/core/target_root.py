"""--root and --pmconfig: the other system a gpu command works on, and why one
is refused."""

from __future__ import annotations

import argparse
import os
import stat
from pathlib import Path

OFFLINE_PACMAN_CONFIG = Path("/opt/mhwd/pacman-mhwd.conf")


def target_root(args: argparse.Namespace) -> Path:
    return args.root if getattr(args, "root", None) else Path("/")


def _untrusted(path: Path) -> str | None:
    """Why ``path`` could be controlled by someone other than root, or None."""
    try:
        info = os.lstat(path)
    except OSError as error:
        return f"{path}: {error.strerror}"
    if stat.S_ISLNK(info.st_mode):
        return f"{path} is a symbolic link"
    if info.st_uid != 0:
        return f"{path} is not owned by root"
    if info.st_mode & 0o022:
        return f"{path} is writable by group or others"
    return None


# Paths of a target system whose owner decides what runs inside it: pacman
# --root runs install scriptlets and hooks chrooted there, as root.
_ROOT_SKELETON = ("", "etc", "usr", "usr/bin", "usr/lib")
_ROOT_HOOK_DIRS = (
    "usr/share",
    "usr/share/libalpm",
    "usr/share/libalpm/hooks",
    "etc/pacman.d",
    "etc/pacman.d/hooks",
)


def _untrusted_ancestor(path: Path) -> str | None:
    """A directory above ``path`` someone else could swap it out of: owned by
    another user, or writable by others without the sticky bit (/tmp, where
    the installer mounts its target, has it)."""
    for parent in Path(os.path.abspath(path)).parents:
        try:
            info = os.lstat(parent)
        except OSError as error:
            return f"{parent}: {error.strerror}"
        if info.st_uid != 0:
            return f"{parent} is not owned by root"
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            return f"{parent} is writable by group or others"
    return None


def _unresolved(path: Path) -> str | None:
    """A name the kernel resolves through a symbolic link or "..": what is
    checked now need not be what pacman opens later."""
    if ".." in path.parts:
        return f"{path} contains .."
    real = os.path.realpath(path)
    if real != os.path.abspath(path):
        return f"{path} resolves to {real}"
    return None


def _untrusted_mount(path: Path) -> str | None:
    """A mount that ignores setuid bits holds files whose content a user
    decides, whoever owns them: removable media (udisks), FUSE (fusermount),
    /proc (a process's own cmdline), /sys, /dev and /run. The kernel says
    which mount holds the path."""
    try:
        flags = os.statvfs(path).f_flag
    except OSError as error:
        return f"{path}: {error.strerror}"
    if flags & os.ST_NOSUID:
        return f"{path} is on a nosuid mount"
    return None


def refusal(args: argparse.Namespace) -> str | None:
    """Why --root or --pmconfig is not accepted, or None. They let pacman
    install, as root, from a configuration and into a tree the caller chose, so
    both must be root's alone, as the installer's target and the live medium's
    /opt/mhwd are: named without a symbolic link or "..", on a mount that honors
    setuid bits, owned by root up to /. --pmconfig names nothing but the live
    medium's offline repository."""
    root = getattr(args, "root", None)
    if root:
        reason = _unresolved(root) or _untrusted_mount(root)
        reason = reason or _untrusted_ancestor(root)
        for relative in _ROOT_SKELETON:
            reason = reason or _untrusted(root / relative)
        for relative in _ROOT_HOOK_DIRS:
            if not reason and os.path.lexists(root / relative):
                reason = _untrusted(root / relative)
        if reason:
            return f"--root refused: {reason}"
    pmconfig = getattr(args, "pmconfig", None)
    if pmconfig:
        # A configuration's content is what counts, and ownership cannot
        # vouch for it (/proc/PID/cmdline is root's, its text the caller's):
        # only the live medium's offline repository, its one user.
        if Path(os.path.abspath(pmconfig)) != OFFLINE_PACMAN_CONFIG:
            return f"--pmconfig refused: only {OFFLINE_PACMAN_CONFIG} is accepted"
        reason = _unresolved(pmconfig) or _untrusted_mount(pmconfig)
        reason = reason or _untrusted_ancestor(pmconfig)
        for path in (pmconfig, pmconfig.parent):
            reason = reason or _untrusted(path)
        if reason:
            return f"--pmconfig refused: {reason}"
    return None


def pacman_root(args: argparse.Namespace) -> Path | None:
    root = target_root(args)
    return root if root != Path("/") else None
