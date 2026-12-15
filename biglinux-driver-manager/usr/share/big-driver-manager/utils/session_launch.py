"""Starting the Driver Manager from a dialog that closes right after."""

import subprocess
import sys


def open_driver_manager(*arguments: str) -> None:
    """Start big-driver-manager in the session's own scope, so it outlives the
    dialog that asked for it."""
    try:
        subprocess.Popen(
            [
                "systemd-run",
                "--user",
                "--scope",
                "--",
                "big-driver-manager",
                *arguments,
            ],
            start_new_session=True,
        )
    except OSError as error:
        # The dialog that asked closes: stderr reaches the journal.
        print(f"Driver Manager not started: {error}", file=sys.stderr)
