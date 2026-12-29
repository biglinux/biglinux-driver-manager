"""The commands, links and files the documentation names exist."""

import importlib.machinery
import importlib.util
import re
import shlex
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = (ROOT / "big-driver-manager-cli", ROOT / "biglinux-driver-manager")
PAGES = [
    ROOT / "README.md",
    ROOT / "CONTRIBUTING.md",
    *sorted((ROOT / "docs").glob("*.md")),
    *(package / "README.md" for package in PACKAGES),
]

_FENCE = re.compile(r"^```sh\n(.*?)^```$", re.MULTILINE | re.DOTALL)
_INLINE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
_PROGRAM = re.compile(r"(?:\S*/)?(?:big-drivers|big-driver-manager-cli)\s+(.+)")
_ACTION = re.compile(r"(?:gpu|kernel|mesa) [a-z-]+")


def _parser():
    path = PACKAGES[0] / "usr/bin/big-driver-manager-cli"
    loader = importlib.machinery.SourceFileLoader("documented_cli", str(path))
    module = importlib.util.module_from_spec(
        importlib.util.spec_from_loader(loader.name, loader)
    )
    loader.exec_module(module)
    return module._parser()


def _commands(text):
    """Whole commands from the shell blocks. From a sentence, which can name a
    command without its arguments, the command with --help."""
    for block in _FENCE.findall(text):
        for line in block.replace("\\\n", " ").splitlines():
            if match := _PROGRAM.fullmatch(line.strip()):
                yield shlex.split(match[1])
    for code in _INLINE.findall(_FENCE.sub("", text)):
        if match := _PROGRAM.fullmatch(code):
            yield [*shlex.split(match[1]), "--help"]
        elif _ACTION.fullmatch(code):
            yield [*code.split(), "--help"]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_documented_commands_are_accepted(page, capsys):
    parser = _parser()
    refused = []
    for command in _commands(page.read_text(encoding="utf-8")):
        try:
            parser.parse_args(command)
        except SystemExit as end:
            if end.code:
                refused.append((command, capsys.readouterr().err))
    assert refused == []


@pytest.mark.parametrize("page", PAGES, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_and_files_exist(page):
    text = page.read_text(encoding="utf-8")
    links = re.findall(r"\]\((?!https?://|#)([^)#]+)", text)
    missing = [link for link in links if not (page.parent / link).exists()]
    for path in re.findall(r"`(/(?:etc|usr|opt)/[^`*]+)`", text):
        name = path.strip("/")
        if any((package / name).exists() for package in PACKAGES):
            continue
        # Written while the program runs: its code names it.
        found = subprocess.run(
            ["grep", "-rqF", "--include=*.py", name, *PACKAGES], check=False
        )
        if found.returncode:
            missing.append(path)
    assert missing == []
