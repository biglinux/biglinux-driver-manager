"""Program state files (settings, the ignored devices), replaced whole."""

import contextlib
import json
import os
import sys
import tempfile


def replace_file(path: str, text: str) -> None:
    """Write *text* to *path* through a temporary file in its directory.

    A reader sees the old file or the new one, never part of one. Program
    state needs no fsync: a crash keeps the previous file.
    """
    directory = os.path.dirname(path)
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f"{os.path.basename(path)}.", suffix=".tmp", dir=directory
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_path, path)  # noqa: TID251 - the owner of program-state replaces
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_path)
        raise


def read_ignored(path: str) -> list[str]:
    """What the person chose not to be told about again: a JSON list of names.
    A file that holds anything else is reported and ignores nothing."""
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
        replace_file(path, json.dumps(entries, indent=2))
    except OSError as error:
        print(f"{path} not saved: {error}", file=sys.stderr)
