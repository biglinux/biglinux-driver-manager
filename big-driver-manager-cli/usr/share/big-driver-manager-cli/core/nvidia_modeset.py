"""nvidia_drm's mode setting: the settings that turn it off, and undoing them."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import NamedTuple

from core import initramfs, running_system, term
from core.i18n import _
from core.system_files import write_atomically

PARAMETER = Path("/sys/module/nvidia_drm/parameters/modeset")

# Where modprobe reads options: the first two are the administrator's, the
# others belong to packages.
MODPROBE_DIRS = (Path("/etc/modprobe.d"), Path("/run/modprobe.d"))
MODPROBE_PACKAGE_DIRS = (Path("/usr/lib/modprobe.d"), Path("/lib/modprobe.d"))


def is_false(value: str) -> bool:
    """A kernel boolean parameter's false spellings (kstrtobool)."""
    return value.lower() == "off" or value[:1] in ("0", "n", "N", "f", "F")


class ModesetSource(NamedTuple):
    """A setting that turns NVIDIA modesetting off: a modprobe.d directive,
    from *line* over *lines* physical lines (*text*, joined by newlines), or a
    kernel command line argument (path None, line 0)."""

    path: Path | None
    line: int
    text: str
    lines: int = 1


def editable(source: ModesetSource) -> bool:
    """The administrator's own modprobe.d file, which turn_on may change;
    a kernel argument or a package's file is only named."""
    return (
        source.path is not None
        and source.path.parent in MODPROBE_DIRS
        and not source.path.is_symlink()
    )


def _modeset_off(words: list[str]) -> bool:
    return (
        len(words) > 2
        and words[0] == "options"
        and words[1].replace("-", "_") == "nvidia_drm"
        and any(
            w.partition("=")[0] == "modeset" and is_false(w.partition("=")[2])
            for w in words[2:]
        )
    )


def _directives(lines: list[str]) -> list[tuple[int, int, str]]:
    """modprobe.d's logical lines as kmod reads them, a line ending in a
    backslash joined with the next, the two characters between them dropped:
    (first line number, line count, text)."""
    found = []
    start, parts = 1, []
    for number, line in enumerate(lines, 1):
        parts.append(line.removesuffix("\\"))
        if not line.endswith("\\"):
            found.append((start, len(parts), "".join(parts)))
            start, parts = number + 1, []
    if parts:
        found.append((start, len(parts), "".join(parts)))
    return found


def off_sources(
    cmdline: list[str], directories: tuple[Path, ...] | None = None
) -> list[ModesetSource]:
    """Every setting that turns nvidia_drm's modesetting off. Without it the
    NVIDIA card that shows the screen draws nothing in a Wayland session: the
    session falls back to the firmware's framebuffer, in software."""
    sources = [
        ModesetSource(None, 0, argument)
        for argument in cmdline
        if argument.partition("=")[0] in ("nvidia_drm.modeset", "nvidia-drm.modeset")
        and is_false(argument.partition("=")[2])
    ]
    # kmod reads one file per name, from the first directory that has it.
    seen = set()
    for directory in directories or (*MODPROBE_DIRS, *MODPROBE_PACKAGE_DIRS):
        for path in sorted(directory.glob("*.conf")):
            if path.name in seen:
                continue
            seen.add(path.name)
            try:
                text = path.read_text(encoding="utf-8", errors="surrogateescape")
            except OSError:
                continue
            lines = text.splitlines()
            sources += [
                ModesetSource(
                    path, start, "\n".join(lines[start - 1 : start - 1 + count]), count
                )
                for start, count, text in _directives(lines)
                if _modeset_off(text.split("#", 1)[0].split())
            ]
    return sources


def turn_on(sources: list[ModesetSource]) -> list[Path]:
    """Comment out each editable source's lines; the directive's other options
    stay, on a line of their own. Each file is kept as it was beside it, under
    a name modprobe does not read and that replaces no earlier copy, with the
    file's mode. Returns the copies. ValueError for a source that is not
    editable or a file that changed since it was read."""
    by_file: dict[Path, list[ModesetSource]] = {}
    for source in sources:
        if source.path is None or not editable(source):
            raise ValueError(
                f"{source.path or source.text} is not the administrator's file"
            )
        by_file.setdefault(source.path, []).append(source)
    copies = []
    for path, found in by_file.items():
        # As written, line endings included: only the found lines change.
        with path.open(
            encoding="utf-8", errors="surrogateescape", newline=""
        ) as handle:
            content = handle.read()
        mode = stat.S_IMODE(path.stat().st_mode)
        lines = content.splitlines(keepends=True)
        for source in found:
            first = source.line - 1
            block = lines[first : first + source.lines]
            texts = [line.rstrip("\r\n") for line in block]
            if source.line < 1 or "\n".join(texts) != source.text:
                raise ValueError(f"{path} changed since it was read")
            directive = "".join(text.removesuffix("\\") for text in texts)
            words = directive.split("#", 1)[0].split()
            kept = [w for w in words[2:] if w.partition("=")[0] != "modeset"]
            ending = block[-1][len(texts[-1]) :] or "\n"
            edited = "".join(
                "# " + text + (line[len(text) :] or "\n")
                for text, line in zip(texts, block, strict=True)
            )
            if kept:
                edited += " ".join(words[:2] + kept) + ending
            # One slot per physical line keeps the next sources' numbers.
            lines[first : first + source.lines] = [edited] + [""] * (source.lines - 1)
        copy = path.with_name(path.name + ".bak")
        number = 1
        while copy.exists():
            copy = path.with_name(f"{path.name}.bak{number}")
            number += 1
        write_atomically(copy, content, mode)
        write_atomically(path, "".join(lines), mode)
        copies.append(copy)
    return copies


def enable() -> int:
    """Comment out the administrator's modprobe.d lines that turn NVIDIA
    modesetting off, and rebuild the initramfs that copies them, or finish a
    rebuild an earlier run left owed; a kernel argument or a package's file
    is only named."""
    sources = off_sources(running_system.cmdline_args())
    for source in sources:
        if source.path is None:
            term.show_error(
                _(
                    "The kernel command line turns NVIDIA mode setting off ({}): "
                    "remove it in the boot loader's settings."
                ).format(source.text)
            )
        elif not editable(source):
            term.show_error(
                _(
                    "{path} turns NVIDIA mode setting off on line {line}; it belongs "
                    "to a package, so it is left as it is."
                ).format(path=source.path, line=source.line)
            )
    own = [s for s in sources if editable(s)]
    if not own and not initramfs.REBUILD_OWED.exists():
        term.show_error(_("No administrator setting turns NVIDIA mode setting off."))
        return term.EXIT_FAILED
    try:
        if own:
            # Not edited without the mark: no line would be left to find after a
            # run stopped halfway.
            initramfs.REBUILD_OWED.parent.mkdir(parents=True, exist_ok=True)
            initramfs.REBUILD_OWED.touch()
        copies = turn_on(own)
    except (OSError, ValueError) as error:
        term.show_error(str(error))
        return term.EXIT_FAILED
    for source in own:
        term.show(
            term.info(
                _("Commented out line {line} of {path}").format(
                    line=source.line, path=source.path
                )
            )
        )
    for copy in copies:
        term.show(term.info(_("Kept the previous file as {}").format(copy)))
    if not initramfs.rebuild(bool(own)):
        return term.EXIT_FAILED
    if len(own) < len(sources):
        return term.EXIT_FAILED
    term.show_done(_("NVIDIA mode setting turns on at the next boot."))
    return term.EXIT_OK
