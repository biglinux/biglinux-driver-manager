"""Rebuilding the initramfs, which copies the modprobe.d files."""

from pathlib import Path

from core import term
from core.i18n import _

# An initramfs rebuild that failed or was cut short after its files changed:
# kept until one succeeds, since nothing in the files tells that one is owed.
REBUILD_OWED = Path("/var/lib/big-driver-manager/initramfs-rebuild-owed")


def owe_rebuild() -> None:
    """Marked before the work: a run stopped halfway leaves nothing else that
    tells the next one the initramfs is stale. Never in the way of that work."""
    try:
        REBUILD_OWED.parent.mkdir(parents=True, exist_ok=True)
        REBUILD_OWED.touch()
    except OSError as error:
        term.show_error(str(error))


def rebuild(needed: bool, root: Path = Path("/"), failure: str | None = None) -> bool:
    """mkinitcpio -P when *needed*, or still owed by an earlier failure;
    *failure* is the error shown instead of the usual one. The initramfs of
    another root is that system's to rebuild: mkinitcpio here would rebuild the
    running system's, so it is named instead."""
    if root != Path("/"):
        if needed:
            term.show_note(
                _(
                    "The initramfs of {} still holds the removed settings: "
                    "rebuild it there (mkinitcpio -P)."
                ).format(root)
            )
        return True
    if not (needed or REBUILD_OWED.exists()):
        return True
    owe_rebuild()
    if term.run_shown(["mkinitcpio", "-P"]):
        REBUILD_OWED.unlink(missing_ok=True)
        return True
    term.show_error(failure or _("Rebuilding the initramfs failed."))
    return False
