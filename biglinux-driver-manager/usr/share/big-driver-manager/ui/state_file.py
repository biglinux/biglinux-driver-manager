"""The devices and problems the person chose not to be told about again."""

import json
import sys
from pathlib import Path

from core.system_files import write_atomically


def read_ignored(path: str) -> list[str]:
    """A JSON list of names. A file that holds anything else is reported and
    ignores nothing."""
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
    entries = sorted({*read_ignored(path), *names})
    try:
        write_atomically(Path(path), json.dumps(entries, indent=2), 0o600)
    except OSError as error:
        print(f"{path} not saved: {error}", file=sys.stderr)
