"""Which kernel series kernel.org maintains long term."""

import json
import time
from pathlib import Path

from core.constants import xdg_directory
from core.logging_config import get_logger
from core.system_files import write_atomically

_logger = get_logger("LtsKernels")

_RELEASES_URL = "https://www.kernel.org/releases.json"
# About 6 KB; a captive portal can answer with anything.
_MAX_BYTES = 256 * 1024
# A series becomes or stops being longterm about once a year.
_FRESH_SECONDS = 7 * 86400
# For a computer that never reached kernel.org.
_SHIPPED = ["618", "612", "66", "61"]


def _cache_path() -> Path:
    cache = xdg_directory("XDG_CACHE_HOME", "~/.cache")
    return Path(cache, "big-driver-manager", "lts_versions.json")


def lts_series() -> list[str]:
    """The maintained longterm series as package names write them, "618" for
    linux618: the last list kept."""
    return _read_cache(_cache_path())[0] or _SHIPPED.copy()


def refresh() -> None:
    """Keep kernel.org's list when the one kept is over a week old. A network
    that drops the connection holds this for seconds."""
    cache = _cache_path()
    known, age = _read_cache(cache)
    if known and 0 <= age < _FRESH_SECONDS:
        return
    try:
        series = _fetch()
    except (OSError, ValueError) as error:
        _logger.warning("kernel.org gave no LTS list: %s", error)
        return
    try:
        write_atomically(cache, json.dumps(series), 0o600)
    except OSError as error:
        _logger.debug("The LTS list was not kept: %s", error)


def _fetch() -> list[str]:
    # The network stack costs more to import than the rest of this program,
    # and the boot service imports it all.
    from http.client import HTTPException
    from urllib.request import urlopen

    try:
        with urlopen(_RELEASES_URL, timeout=5) as response:
            releases = json.loads(response.read(_MAX_BYTES))["releases"]
        series = [
            "".join(release["version"].split(".")[:2])
            for release in releases
            if release["moniker"] == "longterm" and not release["iseol"]
        ]
    except (HTTPException, LookupError, TypeError, AttributeError) as error:
        raise ValueError(f"{_RELEASES_URL} gave another answer: {error!r}") from error
    if not series:
        raise ValueError(f"no longterm release in {_RELEASES_URL}")
    return series


def _read_cache(path: Path) -> tuple[list[str], float]:
    """The last list fetched and its age in seconds; none when unreadable."""
    try:
        age = time.time() - path.stat().st_mtime
        series = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], 0
    if isinstance(series, list) and all(
        isinstance(name, str) and name.isdigit() for name in series
    ):
        return series, age
    return [], 0
