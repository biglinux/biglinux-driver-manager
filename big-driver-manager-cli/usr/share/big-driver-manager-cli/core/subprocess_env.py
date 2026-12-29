"""Running commands whose output is read."""

import os
import subprocess

from core.logging_config import get_logger

_logger = get_logger("Commands")


class CommandError(RuntimeError):
    """A query failed: its empty output is no answer."""


def subprocess_env() -> dict[str, str]:
    """Return a subprocess environment with LC_* fully pinned to C.

    LC_ALL alone is insufficient when callers of this helper also set
    LC_MESSAGES, LC_NUMERIC, etc. in their own environment — those
    category-specific vars override LANG but not LC_ALL. Still, we
    clear every LC_* to keep pacman/mhwd output parseable even if the
    child process resets LC_ALL internally.
    """
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("LC_"):
            env[key] = "C"
    env["LANG"] = "C"
    env["LC_ALL"] = "C"
    return env


def optional_output(command: list[str], timeout: int = 10) -> str:
    """What a tool this program can do without prints, "" when it fails."""
    try:
        return subprocess.run(
            command,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=subprocess_env(),
            check=False,
        ).stdout
    except (subprocess.TimeoutExpired, OSError) as error:
        _logger.warning("%s: %s", command[0], error)
        return ""
