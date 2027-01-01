"""One change to the system, as whoever asked for it follows it."""

from __future__ import annotations

import threading
from collections.abc import Callable

from core.logging_config import get_logger
from core.subprocess_env import CommandError

_logger = get_logger("Operation")


class Operation:
    """Tells what a change is doing (``status``), what it printed (``output``)
    and how it ended.

    ``done(succeeded, failure)`` runs once, *failure* being the reason for the
    person or "". The three are called from the operation's own thread.
    """

    def __init__(
        self,
        status: Callable[[str], None],
        output: Callable[[str], None],
        done: Callable[[bool, str], object],
    ) -> None:
        self.status = status
        self.output = output
        self._done = done
        self.failure = ""

    def fail(self, reason: str) -> bool:
        """Record why the change failed; False, for the caller to return."""
        self.failure = reason
        self.output(reason)
        return False

    def start(self, work: Callable[[Operation], bool]) -> None:
        """Run *work*, which returns whether it succeeded, in the background.
        Without a thread for it, ``done`` hears of the failure here."""
        try:
            threading.Thread(target=self.run, args=(work,), daemon=True).start()
        except RuntimeError as error:  # the system has no thread to give
            self._done(self.fail(str(error)), self.failure)

    def run(self, work: Callable[[Operation], bool]) -> None:
        """Run *work* here. An error ends it as failed, or whoever waits for
        ``done`` would wait forever."""
        try:
            succeeded = work(self)
        except CommandError as error:
            _logger.exception("The operation failed")
            succeeded = self.fail(str(error))
        except Exception as error:
            _logger.exception("The operation failed")
            succeeded = self.fail(f"{type(error).__name__}: {error}")
        self._done(succeeded, self.failure)
