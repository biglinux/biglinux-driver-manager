"""Running commands whose output is read."""

import os
import subprocess

from core.logging_config import get_logger

_logger = get_logger("Commands")


class CommandError(RuntimeError):
    """A query failed: its empty output is no answer."""


def subprocess_env() -> dict[str, str]:
    """This environment with the messages of commands in plain English."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith("LC_")}
    return kept | {"LANG": "C", "LC_ALL": "C"}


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
