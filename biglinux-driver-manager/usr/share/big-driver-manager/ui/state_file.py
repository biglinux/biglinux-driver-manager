"""Lists of devices and problems: those the person chose not to be told about
again, and those just told."""

import json
import sys
from collections.abc import Iterable
from pathlib import Path

from core.system_files import write_atomically


def read_names(path: str | Path) -> list[str]:
    """A JSON list of names. A file that holds anything else is reported and
    names nothing."""
    try:
        with open(path, encoding="utf-8") as handle:
            entries = json.load(handle)
        if not isinstance(entries, list) or not all(
            isinstance(entry, str) for entry in entries
        ):
            raise ValueError("not a list of names")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as error:
        print(f"{path} not read: {error}", file=sys.stderr)
        return []
    return entries


def add_ignored(path: str, *names: str) -> None:
    """Add *names* to the list; entries that cannot be read cannot be kept."""
    write_names(path, {*read_names(path), *names})


def write_names(path: str | Path, names: Iterable[str]) -> None:
    """The list whole; a failure is only reported, as no notice depends on it."""
    try:
        write_atomically(Path(path), json.dumps(sorted(names), indent=2), 0o600)
    except OSError as error:
        print(f"{path} not saved: {error}", file=sys.stderr)
