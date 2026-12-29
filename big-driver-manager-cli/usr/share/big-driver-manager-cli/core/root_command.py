"""A command that asks for the administrator's password, followed line by line."""

import subprocess

from core.i18n import _
from core.operation import Operation


def run(operation: Operation, command: list[str], name: str) -> bool:
    """Run *command*, which *name* describes for the person."""
    operation.status(_("Starting {}...").format(name))
    operation.output(_("Command: {}").format(" ".join(command)))
    with subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    ) as process:
        for line in process.stdout:
            if line.strip():
                operation.output(line.strip())
    if process.returncode == 0:
        return True
    return operation.fail(
        _("{} failed (exit code: {})").format(name, process.returncode)
    )
