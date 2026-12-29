"""This boot's video problem and its repair, the same in the login dialog and
on the home page.

big-driver-manager-cli names the problem (gpu_fallback.video_problem) and
its words (gpu_cli.problem_text). An NVIDIA problem is repaired by installing
the driver recommended for the card, as a fresh install would choose it:
packages missing for the running kernel, of another version or of another
branch are replaced in one Pamac transaction.
"""

from __future__ import annotations

import re
import subprocess
import threading
from collections.abc import Callable
from functools import partial

from core import gpu, gpu_cli, gpu_fallback, running_system
from core.gpu_drivers import GpuDriverManager, VideoDriver
from gi.repository import GLib
from utils.i18n import _

from ui.base_page import PackageOperationMixin, present_message

REPAIRABLE = frozenset(
    {
        "nvidia-module-missing",
        "nvidia-version-mismatch",
        "nvidia-firmware-missing",
        "nvidia-failed",
        "nvidia-modeset-off",
    }
)
MODESET_OFF = "nvidia-modeset-off"


def detect() -> tuple[str, str, str] | None:
    """The problem, its title and its explanation, None when the video is
    fine. Reads sysfs and runs modinfo: call it off the main loop."""
    problem = gpu_fallback.video_problem(
        gpu.scan_pci(), cmdline=running_system.cmdline_args()
    )
    return (problem, *gpu_cli.problem_text(problem)) if problem else None


def repair_driver(manager: GpuDriverManager) -> VideoDriver | None:
    """The NVIDIA driver recommended for this card, None when no branch
    drives it. Reads the package list: call it off the main loop."""
    return next(
        (d for d in manager.get_video_drivers() if d.is_nvidia and d.recommended),
        None,
    )


def card_name() -> str:
    """The NVIDIA card's marketing name, "" when lspci cannot tell. Runs
    lspci: call it off the main loop."""
    cards = [
        d for d in gpu.display_devices(gpu.scan_pci()) if d.vendor == gpu.VENDOR_NVIDIA
    ]
    name = gpu_cli.device_name(cards[0].slot) if cards else ""
    # lspci writes the chip, then the product: "TU116 [GeForce GTX 1660 Ti]".
    product = re.search(r"\[(.+)\]$", name)
    return product.group(1) if product else name


def modeset_sources() -> list[gpu_fallback.ModesetSource]:
    """The settings that turn NVIDIA mode setting off, which the repair
    comments out. Reads modprobe.d: call it off the main loop."""
    return gpu_fallback.modeset_off_sources(running_system.cmdline_args())


def _repaired() -> bool:
    """The module the next boot loads and the installed userspace are one
    version, with its GPU firmware in place."""
    try:
        module, userspace = gpu_fallback.nvidia_versions()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return (
        module is not None
        and module == userspace
        and not gpu_fallback.nvidia_firmware_missing()
    )


def success_text(problem: str) -> str:
    """What a successful repair of *problem* means."""
    if problem == "nvidia-failed":
        # Nothing was found wrong on disk: only the restart tells.
        return _("NVIDIA driver installed again. Restart the computer to try it.")
    return _("NVIDIA driver repaired. Restart the computer to use it.")


def _verified(
    check: Callable[[], bool],
    failure: str,
    on_done: Callable[[bool, str | None], None],
) -> Callable[[bool, str | None], None]:
    """*on_done* once *check* confirms the repair, run off the main loop: it
    reads pacman's database and runs modinfo."""

    def done(ok: bool, hint: str | None) -> None:
        if not ok:
            on_done(ok, hint)
            return

        def run() -> None:
            try:
                hint = None if check() else failure
            except Exception as error:  # noqa: BLE001 - shown as the repair's result
                hint = str(error)
            GLib.idle_add(on_done, hint is None, hint)

        threading.Thread(target=run, daemon=True).start()

    return done


def start_repair(
    host: PackageOperationMixin,
    problem: str,
    on_done: Callable[[bool, str | None], None],
    driver: VideoDriver | None = None,
) -> None:
    """Repair *problem* through *host*'s progress dialog: mode setting turned on, or *driver* (else the
    recommended one) installed again. *on_done(success, hint)* runs on the
    main loop; success only once the problem is gone from disk. A failure
    before the progress dialog opens is shown in a message of its own."""
    manager = GpuDriverManager()
    if problem == MODESET_OFF:
        host.start_package_operation(
            manager,
            _("Turning NVIDIA mode setting on"),
            partial(
                manager.run_cli_command,
                ["gpu", "enable-modeset"],
                operation_name=_("Turning NVIDIA mode setting on"),
            ),
            _verified(
                lambda: not modeset_sources(),
                _("A setting still turns NVIDIA mode setting off."),
                on_done,
            ),
        )
        return

    def refused(hint: str) -> None:
        present_message(host.get_root(), _("Repairing the driver failed."), hint)
        on_done(False, None)

    def start(found: VideoDriver | None) -> bool:
        if found is None:
            refused(_("No NVIDIA driver supports this video card."))
            return False
        host.start_package_operation(
            manager,
            _("Repairing the {}").format(found.display_name),
            partial(manager.repair_driver, found),
            _verified(
                _repaired,
                _(
                    "The driver packages were installed, but the NVIDIA module and "
                    "its libraries are still different versions, or its GPU "
                    "firmware is still missing."
                ),
                on_done,
            ),
        )
        return False

    def choose() -> None:
        try:
            found = repair_driver(manager)
        except Exception as error:  # noqa: BLE001 - reported to the person, who is waiting
            GLib.idle_add(refused, str(error))
            return
        GLib.idle_add(start, found)

    if driver is not None:
        start(driver)
        return
    # The package list and the driver database are read off the main loop.
    threading.Thread(target=choose, daemon=True).start()
