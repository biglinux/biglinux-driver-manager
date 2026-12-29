"""pamac in the terminal, as the calling user."""

import signal
import subprocess

from core import pacman, term
from core.i18n import _
from core.privileged import PAMAC, refuse_root
from core.subprocess_env import CommandError


def run(arguments: list[str]) -> int:
    """Pamac shows the transaction and asks its own questions."""
    refuse_root()
    cmd = [PAMAC, *arguments]
    term.show(term.dim("$ " + " ".join(cmd)))
    # Ctrl+C reaches Pamac too, which cancels or finishes and says so: this
    # side waits for it rather than killing it. A Python handler, unlike
    # SIG_IGN, is reset to the default in Pamac across exec.
    previous = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        with subprocess.Popen(cmd) as process:
            return process.wait()
    except OSError as error:
        term.show_error(str(error))
        return term.EXIT_FAILED
    finally:
        signal.signal(signal.SIGINT, previous)


def report_failure(before: dict[str, str], unchanged: str) -> None:
    """Pamac also fails when a package's own script or a hook does, with the
    packages already changed: only an untouched system says *unchanged*."""
    try:
        changed = pacman.installed_versions() != before
    except CommandError as error:
        term.show_error(str(error))
        changed = False
    if changed:
        term.show_error(
            _("Pamac installed or removed packages, but a later step failed.")
        )
    else:
        term.show_error(unchanged)
