"""Program state files (settings, the ignored devices), replaced whole."""

import contextlib
import os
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
