"""What the commands of big-drivers share in the terminal: exit codes,
messages, the question, color, icons and tables.

Color only reaches a terminal. Output that goes through a pipe (the graphical
interface reads this program's output through pkexec, systemd writes it to the
journal) stays plain text, as does anything run with NO_COLOR set, TERM=dumb
or --color=never.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import unicodedata

from core.i18n import _
from core.subprocess_env import subprocess_env

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_USAGE = 2
EXIT_NOT_ROOT = 77

_mode = "auto"  # auto | always | never


def set_mode(mode: str) -> None:
    global _mode
    _mode = mode


def enabled(stream=None) -> bool:
    if _mode == "always":
        return True
    if _mode == "never":
        return False
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return False
    try:
        return stream.isatty()
    except (AttributeError, ValueError):
        return False


_CODES = {
    "bold": "1",
    "dim": "2",
    "underline": "4",
    "red": "31",
    "green": "32",
    "yellow": "33",
    "blue": "34",
    "magenta": "35",
    "cyan": "36",
    "gray": "90",
}


def style(text: str, *names: str, stream=None) -> str:
    if not names or not enabled(stream):
        return text
    codes = ";".join(_CODES[name] for name in names)
    return f"\033[{codes}m{text}\033[0m"


def bold(text: str) -> str:
    return style(text, "bold")


def dim(text: str) -> str:
    return style(text, "dim")


# Icons degrade to ASCII when the terminal cannot show them.
def _icon(fancy: str, plain: str) -> str:
    encoding = (getattr(sys.stdout, "encoding", "") or "").lower()
    return fancy if "utf" in encoding else plain


def ok(text: str) -> str:
    return f"{style(_icon('✔', '+'), 'bold', 'green')} {text}"


def warn(text: str) -> str:
    return f"{style(_icon('⚠', '!'), 'bold', 'yellow')} {text}"


def fail(text: str) -> str:
    return f"{style(_icon('✖', 'x'), 'bold', 'red', stream=sys.stderr)} {text}"


def info(text: str) -> str:
    return f"{style(_icon('•', '*'), 'cyan')} {text}"


def step(text: str) -> str:
    return f"{style(_icon('→', '>'), 'bold', 'blue')} {text}"


def bullet_on() -> str:
    return style(_icon("●", "*"), "green")


def bullet_off() -> str:
    return style(_icon("○", "-"), "gray")


def heading(text: str) -> str:
    line = _icon("─", "-") * max(width(text), 8)
    return f"\n{style(text, 'bold', 'cyan')}\n{style(line, 'cyan')}"


def label(name: str, value: str) -> str:
    """'Name: value' with the name in bold, for key/value summaries."""
    return f"  {bold(name + ':')} {value}"


def width(text: str) -> int:
    """Columns a string takes: wide (CJK) characters count twice, escape
    sequences and combining marks count nothing."""
    total, i = 0, 0
    while i < len(text):
        if text[i] == "\033":
            end = text.find("m", i)
            i = len(text) if end == -1 else end + 1
            continue
        char = text[i]
        if not unicodedata.combining(char):
            total += 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        i += 1
    return total


def pad(text: str, columns: int) -> str:
    return text + " " * max(columns - width(text), 0)


def table(rows: list[list[str]], indent: int = 2) -> str:
    """Rows of cells aligned in columns (the last column is not padded)."""
    if not rows:
        return ""
    columns = max(len(row) for row in rows)
    widths = [
        max((width(row[c]) for row in rows if c < len(row)), default=0)
        for c in range(columns)
    ]
    lines = []
    for row in rows:
        cells = [
            pad(cell, widths[c]) if c < len(row) - 1 else cell
            for c, cell in enumerate(row)
        ]
        lines.append(" " * indent + "  ".join(cells).rstrip())
    return "\n".join(lines)


def show(text: str = "", stream=None) -> None:
    stream = stream or sys.stdout
    try:
        print(text, file=stream, flush=True)
    except BrokenPipeError:
        # Whoever read the output is gone (an interface that closed): work
        # begun as root is finished all the same.
        nowhere = os.open(os.devnull, os.O_WRONLY)
        os.dup2(nowhere, stream.fileno())
        os.close(nowhere)


def show_error(text: str) -> None:
    show(fail(text), sys.stderr)


def show_note(text: str) -> None:
    show(warn(text))


def show_done(text: str) -> None:
    show(ok(text))


def run_shown(command: list[str], **environment: str) -> bool:
    """Show *command* and run it; False when it fails."""
    show(dim("$ " + " ".join(command)))
    try:
        result = subprocess.run(
            command, env={**subprocess_env(), **environment}, check=False
        )
    except OSError as error:
        show_error(str(error))
        return False
    return result.returncode == 0


def confirm(question: str, default: bool, args: argparse.Namespace) -> bool:
    if args.yes:
        return True
    if not sys.stdin.isatty():
        show_error(_("There is no terminal to confirm in: add --yes."))
        return False
    choices = _("[Y/n]") if default else _("[y/N]")
    prompt = f"{style('?', 'bold', 'magenta')} {bold(question)} {choices} "
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        show()
        return False
    if not answer:
        return default
    # Translators: the answer meaning "yes" at a [Y/n] prompt; only its first
    # letter is compared. English "y" is always accepted too.
    return answer[0] in {"y", _("y")[:1].lower()}
