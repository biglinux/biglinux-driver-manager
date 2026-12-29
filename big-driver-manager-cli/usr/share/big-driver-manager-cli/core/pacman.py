"""What pacman knows: the installed packages and those the repositories offer.

Queries only: installing and removing goes through Pamac (``pamac_window``)
or, on live media, through pacman in ``gpu_install``. A query that fails raises
CommandError, since its empty answer would read as nothing installed or
nothing offered.
"""

import functools
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import NamedTuple

from core.i18n import _
from core.subprocess_env import CommandError, subprocess_env

_SYNC_DIR = Path("/var/lib/pacman/sync")
_LOG = Path("/var/log/pacman.log")
# Only the tail of pacman.log is scanned for the last database sync.
_LOG_TAIL_BYTES = 512 * 1024
_SYNC_LOG_RE = re.compile(
    r"^\[(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})[^\]]*\] \[PACMAN\] "
    r"synchronizing package lists",
    re.MULTILINE,
)


class RepositoryPackage(NamedTuple):
    version: str
    repository: str


class Repositories(NamedTuple):
    """The packages the enabled repositories offer, each from the first that
    has it, where pacman installs it from. ``errors`` says why part of them
    could not be read: a package missing from the list may then exist."""

    packages: dict[str, RepositoryPackage]
    errors: list[str]


def _query(
    *arguments: str, root: Path | None = None, config: Path | None = None
) -> subprocess.CompletedProcess[str]:
    command = ["pacman"]
    if config:
        command += ["--config", str(config)]
    if root:
        command += ["--root", str(root)]
    try:
        return subprocess.run(
            [*command, *arguments],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            env=subprocess_env(),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CommandError(str(error)) from error


def _reason(result: subprocess.CompletedProcess[str]) -> str:
    errors = [
        line.removeprefix("error: ")
        for line in result.stderr.splitlines()
        if line.startswith("error: ")
    ]
    return "; ".join(errors) or f"{' '.join(result.args)}: {result.returncode}"


def installed_versions(root: Path | None = None) -> dict[str, str]:
    """The version of every installed package. No system has none, so an
    empty list is a database pacman could not read."""
    unread = _("The installed packages could not be read: {}")
    try:
        result = _query("-Q", root=root)
    except CommandError as error:
        raise CommandError(unread.format(error)) from error
    versions = dict(line.split() for line in result.stdout.splitlines())
    if result.returncode != 0 or not versions:
        raise CommandError(unread.format(_reason(result)))
    return versions


def repositories(root: Path | None = None, config: Path | None = None) -> Repositories:
    unread = _("The package repositories could not be read: {}")
    try:
        result = _query("-Sl", root=root, config=config)
    except CommandError as error:
        raise CommandError(unread.format(error)) from error
    if result.returncode != 0:
        raise CommandError(unread.format(_reason(result)))
    packages: dict[str, RepositoryPackage] = {}
    for line in result.stdout.splitlines():
        repository, name, version = line.split()[:3]
        packages.setdefault(name, RepositoryPackage(version, repository))
    # pacman exits 0 with a database missing or damaged and answers from the
    # others.
    errors = [
        line
        for line in result.stderr.splitlines()
        if line.startswith(("error: ", "warning: database file for "))
    ]
    if root is None and config is None:
        errors += _empty_databases()
    return Repositories(packages, errors)


def _empty_databases() -> list[str]:
    """The enabled repositories whose database has zero bytes, as a crash
    leaves it: pacman reads one as a repository without packages, with no
    word."""
    try:
        empty = [p for p in _SYNC_DIR.glob("*.db") if not p.stat().st_size]
    except OSError as error:  # replaced by a refresh meanwhile
        return [str(error)]
    if not empty:
        return []
    listed = subprocess.run(
        ["pacman-conf", "--repo-list"],
        capture_output=True,
        text=True,
        env=subprocess_env(),
        check=False,
    )
    enabled = listed.stdout.split()
    return [
        f"{path}: 0 B"
        for path in sorted(empty)
        if listed.returncode != 0 or path.stem in enabled
    ]


def file_owner(path: Path) -> str:
    """The package that installed *path*, "" when none did."""
    result = _query("-Qqo", str(path))
    return result.stdout.split()[0] if result.returncode == 0 else ""


def package_files(package: str) -> list[str]:
    result = _query("-Qlq", "--", package)
    if result.returncode != 0:
        raise CommandError(_reason(result))
    return result.stdout.splitlines()


def removal_breaks(packages: list[str], root: Path | None = None) -> set[str]:
    """Installed packages whose dependencies removing *packages* would break,
    as pacman's own dry run decides, other providers counted."""
    result = _query("-Rp", "--print-format", "%n", "--", *packages, root=root)
    if result.returncode == 0:
        return set()
    # ":: removing nvidia-utils breaks dependency 'nvidia-utils' required by x"
    broken = {
        line.rsplit(" required by ", 1)[1].strip()
        for line in result.stdout.splitlines()
        if " breaks dependency " in line and " required by " in line
    }
    if not broken:
        raise CommandError(
            _("pacman could not check what the removal breaks: {}").format(
                _reason(result)
            )
        )
    return broken


def removal_with_dependencies(packages: list[str]) -> list[str]:
    """*packages* and the dependencies only they need. A target others need
    drops out and the rest goes, as with Pamac's --unneeded."""
    result = _query("-Rsup", "--print-format", "%n", "--", *packages)
    if result.returncode != 0:
        return packages  # nothing pacman can remove, so nothing freed
    return [*packages, *result.stdout.split()]


def install_error(packages: list[str]) -> str | None:
    """Why pacman cannot install *packages* together, from a dry run: the
    first lines of its error, "" when it gave none, None when it can."""
    try:
        result = _query("-Sp", "--print-format", "%n %v", "--", *packages)
    except CommandError as error:
        return str(error)
    if result.returncode == 0:
        return None
    lines = [
        line.strip()
        for line in (result.stderr + "\n" + result.stdout).splitlines()
        if line.strip().startswith(("error:", "::"))
    ]
    return "\n".join(lines[:6])


class PackageFile(NamedTuple):
    version: str
    location: str  # a repository URL, or a path in pacman's cache


def repository_files(packages: list[str]) -> dict[str, PackageFile]:
    """Where pacman would take each of *packages* from."""
    result = _query("-Sp", "--print-format", "%n %v %l", "--", *packages)
    if result.returncode != 0:
        raise CommandError(_reason(result))
    files = {}
    for line in result.stdout.splitlines():
        name, version, location = line.split(maxsplit=2)
        files[name] = PackageFile(version, location.removeprefix("file://"))
    return files


def last_sync_age_days(now: float | None = None) -> float | None:
    """Return how many days ago the pacman sync databases were refreshed.

    The db file mtimes alone are unreliable (pacman keeps them when the mirror
    has nothing new), so the newest of: sync dir/file mtimes and the last
    "synchronizing package lists" entry in pacman.log is used.
    Returns None when nothing can be determined.
    """
    stamps: list[float] = []
    try:
        stamps.append(_SYNC_DIR.stat().st_mtime)
        stamps.extend(p.stat().st_mtime for p in _SYNC_DIR.iterdir())
    except OSError:
        pass
    log_stamp = _last_sync_from_log()
    if log_stamp is not None:
        stamps.append(log_stamp)
    if not stamps:
        return None
    now = time.time() if now is None else now
    return max(0.0, (now - max(stamps)) / 86400)


def _last_sync_from_log() -> float | None:
    try:
        with _LOG.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - _LOG_TAIL_BYTES))
            tail = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    matches = _SYNC_LOG_RE.findall(tail)
    if not matches:
        return None
    day, hour = matches[-1]
    try:
        return time.mktime(time.strptime(f"{day} {hour}", "%Y-%m-%d %H:%M"))
    except ValueError:
        return None


class PackageLists:
    """The running system's installed and repository packages, read once and
    kept until ``refresh``: a window asks about hundreds of names, and reading
    the repositories takes pacman about a quarter of a second."""

    def __init__(self) -> None:
        self._installed: dict[str, str] | None = None
        self._repositories: Repositories | None = None
        # One each: the installed list answers at once while the other loads.
        self._installed_lock = threading.Lock()
        self._repositories_lock = threading.Lock()

    def refresh(self) -> None:
        """Ask pacman again next time, after a transaction."""
        with self._installed_lock:
            self._installed = None
        with self._repositories_lock:
            self._repositories = None

    def installed(self) -> dict[str, str]:
        """``installed_versions``."""
        with self._installed_lock:
            if self._installed is None:
                self._installed = installed_versions()
            return self._installed

    def repositories(self) -> Repositories:
        """``repositories``; a list with errors is not kept."""
        with self._repositories_lock:
            if self._repositories is not None:
                return self._repositories
            answer = repositories()
            if not answer.errors:
                self._repositories = answer
            return answer


@functools.cache
def shared_lists() -> PackageLists:
    """The lists every manager and page of this process reads."""
    return PackageLists()
