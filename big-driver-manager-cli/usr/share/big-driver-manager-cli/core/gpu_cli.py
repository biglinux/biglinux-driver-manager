"""``big-driver-manager-cli gpu ...``: graphics drivers without mhwd.

detect     what display controllers, kernels and virtualization there are
plan       what ``install`` would do (no root needed)
install    install the drivers the machine needs: through Pamac on an
           installed system, then ``configure``; with pacman on live media
           and for the installer (--root, --pmconfig)
remove     remove the NVIDIA proprietary driver through Pamac, then
           ``configure``
configure  make the system files match the installed driver (root)
mode       hybrid | nvidia | integrated on an integrated + NVIDIA machine
status     recorded mode and hardware
boot       what runs before the display manager on every boot
"""

from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from pathlib import Path

from core import (
    display_guard,
    gpu_install,
    gpu_mode,
    gpu_plan,
    gpu_report,
    gpu_setup,
    kernel_packages,
    nvidia_branches,
    nvidia_modeset,
    pacman,
    pci,
    privileged,
    running_system,
    target_root,
    term,
    video_diagnosis,
)
from core.i18n import _


def add_parser(verbs: argparse._SubParsersAction) -> None:
    parser = verbs.add_parser("gpu", help=_("graphics drivers and GPU modes"))
    actions = parser.add_subparsers(dest="gpu_action", metavar=_("ACTION"))

    def target_options(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--root", type=Path, help=_("target system (installer)"))
        sub.add_argument(
            "--pmconfig",
            type=Path,
            help=_("pacman configuration, e.g. the live medium's offline repository"),
        )

    def driver_options(sub: argparse.ArgumentParser) -> None:
        group = sub.add_mutually_exclusive_group()
        group.add_argument(
            "--free", action="store_true", help=_("open source drivers only")
        )
        group.add_argument(
            "--from-cmdline",
            action="store_true",
            help=_("driver=free|nonfree from the kernel command line (live media)"),
        )

    detect = actions.add_parser("detect", help=_("show the hardware"))
    detect.add_argument("--json", action="store_true", help=_("JSON output"))

    plan = actions.add_parser("plan", help=_("show what install would do"))
    driver_options(plan)
    target_options(plan)
    plan.add_argument("--json", action="store_true", help=_("JSON output"))

    install = actions.add_parser(
        "install",
        help=_("install the drivers this machine needs"),
        description=_(
            "Install the drivers this machine needs. On an installed system "
            "Pamac installs them and asks in the terminal, then the system "
            "files are set up as administrator; on live media and with --root "
            "or --pmconfig, pacman installs them."
        ),
    )
    driver_options(install)
    target_options(install)
    install.add_argument(
        "--no-load",
        action="store_true",
        help=_(
            "change packages and files only, with pacman: no module is loaded "
            "or unloaded (inside a chroot of another system)"
        ),
    )
    for sub in (plan, install):
        sub.add_argument(
            "--nvidia-branch",
            choices=list(nvidia_branches.BRANCHES),
            help=_(
                "instead of the recommended NVIDIA driver (must be able to drive the GPU)"
            ),
        )

    actions.add_parser(
        "remove", help=_("remove the NVIDIA proprietary driver, through Pamac")
    )
    configure = actions.add_parser(
        "configure",
        help=_("set up the system files for the installed graphics driver"),
    )
    # The package hook runs it inside the transaction, where no module loads.
    configure.add_argument("--no-load", action="store_true", help=argparse.SUPPRESS)

    mode = actions.add_parser("mode", help=_("choose which GPU a hybrid machine uses"))
    mode.add_argument("mode", choices=gpu_mode.MODES)
    mode.add_argument("--root", type=Path, help=_("target system (installer)"))

    status = actions.add_parser("status", help=_("recorded GPU mode and hardware"))
    status.add_argument("--json", action="store_true", help=_("JSON output"))

    actions.add_parser("boot", help=_("run by big-driver-manager-gpu.service"))
    actions.add_parser(
        "check", help=_("warn about kernels without their NVIDIA module (pacman hook)")
    )
    actions.add_parser(
        "problem", help=_("name what is wrong with the video this boot (login notice)")
    )
    actions.add_parser(
        "enable-modeset",
        help=_("comment out the settings that turn NVIDIA mode setting off (repair)"),
    )
    actions.add_parser(
        "display-check",
        help=_(
            "draw the login screen in software, or with nouveau, when none "
            "appears (service)"
        ),
    )
    actions.add_parser(
        "display-failed",
        help=_(
            "draw the login screen in software, or with nouveau, after the "
            "display manager failed (OnFailure)"
        ),
    )


def _show(as_json: bool, info: dict, show: Callable[[dict], None], **layout) -> int:
    if as_json:
        term.show(json.dumps(info, **layout))
    else:
        show(info)
    return term.EXIT_OK


def _show_plan(args: argparse.Namespace) -> int:
    pacman_root = target_root.pacman_root(args)
    installed = pacman.installed_versions(pacman_root)
    kernels = kernel_packages.installed_kernels(target_root.target_root(args))
    try:
        plan = gpu_install.plan_from_options(args, installed, kernels)
    except ValueError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    if not args.json:
        gpu_report.describe_plan(plan)
        return term.EXIT_OK
    replace, blocked = gpu_plan.packages_to_replace(
        plan, installed, kernels, pacman_root
    )
    info = {
        **plan.to_dict(),
        "replace": replace,
        # What else removing them breaks.
        "blocked": sorted(blocked),
        "missing": gpu_plan.essential_missing(plan),
    }
    term.show(json.dumps(info, indent=2))
    return term.EXIT_OK


def _show_problem() -> int:
    """One line each, for the login notice: the answer, title, explanation."""
    problem = video_diagnosis.video_problem(
        pci.scan_pci(), cmdline=running_system.cmdline_args()
    )
    if problem:
        term.show("\n".join((problem, *video_diagnosis.problem_text(problem))))
    return term.EXIT_OK


def _configure(load: bool) -> int:
    if not load and os.environ.get(gpu_install.SETUP_FOLLOWS):
        return term.EXIT_OK
    if (
        not load
        and running_system.in_chroot()
        and not running_system.HOST_LIVE_MARKER.exists()
    ):
        # The package hook in an image build: the build host's cards are not
        # the ones the target system will run on. A chroot opened from live
        # media (the installer's mhwd job) runs on the target machine.
        term.show(
            term.info(_("Inside a chroot: the graphics settings stay as they are."))
        )
        return term.EXIT_OK
    return gpu_setup.configure(load)


# Started by units and by the repair, as root already.
ROOT_ONLY = {
    "boot": gpu_setup.boot,
    "display-check": display_guard.display_check,
    "display-failed": display_guard.display_failed,
    "enable-modeset": nvidia_modeset.enable,
}


def run(args: argparse.Namespace) -> int:
    action = args.gpu_action or "detect"
    refusal = target_root.refusal(args)
    if refusal:
        term.show_error(refusal)
        return term.EXIT_USAGE

    if action == "detect":
        as_json = getattr(args, "json", False)
        info = gpu_report.detect_info()
        return _show(as_json, info, gpu_report.show_detect, indent=2)
    if action == "status":
        info = gpu_report.status_info(pacman.installed_versions())
        return _show(args.json, info, gpu_report.show_status)
    if action == "plan":
        return _show_plan(args)
    if action == "problem":
        return _show_problem()
    if action == "check":
        return gpu_setup.check_kernels()
    if action == "remove":
        return gpu_install.remove()
    if action == "install" and not gpu_install.uses_pacman(args):
        return gpu_install.install_with_pamac(args)

    if action in ROOT_ONLY:
        if not privileged.is_root():
            term.show_error(_("This needs administrator rights."))
            return term.EXIT_NOT_ROOT
        return ROOT_ONLY[action]()
    if not privileged.is_root():
        return privileged.elevate(getattr(args, "argv", None) or ["gpu", action])
    if action == "install":
        return gpu_install.install_with_pacman(args)
    if action == "configure":
        return _configure(load=not args.no_load)
    return gpu_setup.apply_mode(
        args.mode, target_root.target_root(args), running_system.LIVE_MARKER.exists()
    )
