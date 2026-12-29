"""This boot's video problem and its repair, the same in the login dialog and
on the home page.

core.video_diagnosis names the problem and its words. An NVIDIA problem is
repaired by installing the driver recommended for the card, as a fresh install
would choose it: packages missing for the running kernel, of another version or
of another branch are replaced in one Pamac transaction.
"""

from collections.abc import Callable
from functools import partial

from core import (
    gpu_drivers,
    nvidia_modeset,
    pci,
    privileged,
    root_command,
    running_system,
    video_diagnosis,
)
from core.gpu_drivers import VideoDriver
from core.graphics_cards import graphics_cards
from core.operation import Operation

from ui.base_page import PackageOperations
from ui.i18n import _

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
    problem = video_diagnosis.video_problem(
        pci.scan_pci(), cmdline=running_system.cmdline_args()
    )
    return (problem, *video_diagnosis.problem_text(problem)) if problem else None


def recommended_driver() -> VideoDriver | None:
    """The NVIDIA driver recommended for this card, None when no branch
    drives it. Reads the package list: call it off the main loop."""
    return next(
        (d for d in gpu_drivers.get_video_drivers() if d.is_nvidia and d.recommended),
        None,
    )


def card_name() -> str:
    """The NVIDIA card's name, "" without one. Runs lspci: call it off the
    main loop."""
    return next((c.name for c in graphics_cards() if c.vendor == "nvidia"), "")


def modeset_sources() -> list[nvidia_modeset.ModesetSource]:
    """The settings that turn NVIDIA mode setting off, which the repair
    comments out. Reads modprobe.d: call it off the main loop."""
    return nvidia_modeset.off_sources(running_system.cmdline_args())


def success_text(problem: str) -> str:
    """What a successful repair of *problem* means."""
    if problem == "nvidia-failed":
        # Nothing was found wrong on disk: only the restart tells.
        return _("NVIDIA driver installed again. Restart the computer to try it.")
    return _("NVIDIA driver repaired. Restart the computer to use it.")


def _turn_modeset_on(operation: Operation) -> bool:
    command = privileged.cli_command(["gpu", "enable-modeset"])
    if not root_command.run(operation, command, _("Turning NVIDIA mode setting on")):
        return False
    if modeset_sources():
        return operation.fail(_("A setting still turns NVIDIA mode setting off."))
    return True


def _install_again(operation: Operation, driver: VideoDriver | None) -> bool:
    driver = driver or recommended_driver()
    if driver is None:
        return operation.fail(_("No NVIDIA driver supports this video card."))
    if not gpu_drivers.repair_driver(operation, driver):
        return False
    try:
        module, userspace = video_diagnosis.nvidia_versions()
        repaired = module is not None and module == userspace
    except FileNotFoundError:
        # The running kernel was replaced meanwhile: only the restart tells.
        repaired = True
    if not repaired or video_diagnosis.nvidia_firmware_missing():
        return operation.fail(
            _(
                "The driver packages were installed, but the NVIDIA module and "
                "its libraries are still different versions, or its GPU "
                "firmware is still missing."
            )
        )
    return True


def start_repair(
    page: PackageOperations,
    problem: str,
    on_done: Callable[[bool, str], None],
    driver: VideoDriver | None = None,
) -> None:
    """Repair *problem* through *page*'s progress dialog: mode setting turned
    on, or *driver*, else the recommended one, installed again. It succeeds only
    once the problem is gone from disk."""
    if problem == MODESET_OFF:
        page.start_operation(
            _("Turning NVIDIA mode setting on"), _turn_modeset_on, on_done
        )
    else:
        page.start_operation(
            _("Repairing the NVIDIA driver"),
            partial(_install_again, driver=driver),
            on_done,
        )
