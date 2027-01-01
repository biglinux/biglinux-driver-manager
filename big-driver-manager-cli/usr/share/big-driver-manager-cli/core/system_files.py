"""Files this program writes: the system's under /etc, /run and /var/lib, here
or in the root of another system, and the person's settings and cache."""

import os
import threading
from pathlib import Path

# The staging file is named for the process: its threads take turns.
_STAGING = threading.Lock()


def write_atomically(target: Path, content: str, mode: int = 0o644) -> None:
    """Replace ``target`` whole: a crash or kill leaves the old file or the new
    one; without fsync a power cut may leave the new one empty. The readers of
    modprobe.d and its like skip the staging name, which starts with a dot and
    does not end in .conf. A symbolic link at ``target`` is replaced, not
    followed. Whatever the caller's umask, the file takes *mode*, and who may
    read it may enter the directories made for it."""
    missing = [d for d in (target.parent, *target.parent.parents) if not d.exists()]
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            continue  # another writer made it meanwhile, with its own mode
        os.chmod(directory, mode | 0o700 | (mode & 0o444) >> 2)
    # A writer killed between write and replace left its staging file.
    prefix = f".{target.name}."
    for leftover in target.parent.iterdir():
        pid = leftover.name.removeprefix(prefix)
        if not (
            leftover.name.startswith(prefix)
            and pid.isdigit()
            and not Path("/proc", pid).exists()
        ):
            continue
        try:
            owned = leftover.lstat().st_uid == os.geteuid()
        except FileNotFoundError:
            continue  # another writer cleared it first
        if owned:
            leftover.unlink(missing_ok=True)
    staged = target.with_name(f"{prefix}{os.getpid()}")
    with _STAGING:
        staged.unlink(missing_ok=True)
        try:
            fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
            # A person's file may not be UTF-8: read with surrogateescape, its
            # bytes return as they were.
            with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as file:
                os.fchmod(file.fileno(), mode)  # whatever the umask
                file.write(content)
            os.replace(staged, target)  # noqa: TID251 - the owner of the replaces
        except OSError:
            staged.unlink(missing_ok=True)
            raise


def in_root(root: Path, relative: str, follow: bool = False) -> Path:
    """``root / relative`` as a chroot into ``root`` sees it: a symbolic link
    on the way, absolute or with "..", resolves inside ``root``, never into
    the running system. The last component is followed only with ``follow``,
    to read it; otherwise it is replaced or removed."""
    if root == Path("/"):
        return root / relative
    asked = Path(relative)
    pending = list(asked.parts if follow else asked.parent.parts)
    resolved: list[str] = []
    links = 0
    while pending:
        part = pending.pop(0)
        if part == "..":
            if resolved:
                resolved.pop()
            continue
        path = root.joinpath(*resolved, part)
        if not path.is_symlink():
            resolved.append(part)
            continue
        links += 1
        if links > 40:  # the kernel's own limit (ELOOP)
            raise OSError(f"{root / relative}: too many levels of symbolic links")
        link = Path(os.readlink(path))
        parts = list(link.parts)
        if link.is_absolute():
            # The anchor is "//" for a link starting with exactly two slashes.
            resolved, parts = [], parts[1:]
        pending = parts + pending
    if follow:
        return root.joinpath(*resolved)
    return root.joinpath(*resolved, asked.name)


def remove_files(root: Path, relatives: list[str]) -> list[str]:
    """Remove those of ``relatives`` that are files or links under ``root``;
    the ones removed, in order. A link is not followed: its target may exist
    only inside ``root``."""
    removed = []
    for relative in relatives:
        target = in_root(root, relative)
        if target.is_symlink() or target.is_file():
            target.unlink()
            removed.append(relative)
    return removed


def is_written(target: Path, content: str) -> bool:
    """``target`` already holds ``content`` as a file of its own: a link is
    replaced, since in another root it would be read through the running
    system."""
    return (
        not target.is_symlink()
        and target.is_file()
        and target.read_bytes() == content.encode()
    )


def write_files(files: dict[str, str], root: Path = Path("/")) -> list[Path]:
    written = []
    for relative, content in files.items():
        target = in_root(root, relative)
        if is_written(target, content):
            continue
        write_atomically(target, content)
        written.append(target)
    return written
