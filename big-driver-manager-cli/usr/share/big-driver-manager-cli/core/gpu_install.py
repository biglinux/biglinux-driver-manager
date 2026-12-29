"""``gpu install`` and ``gpu remove``: through Pamac as the calling user on an
installed system, with pacman as root on live media, for the installer and
inside a chroot."""

from __future__ import annotations

import argparse
import sys

from core import (
    gpu_fallback,
    gpu_plan,
    gpu_report,
    gpu_setup,
    kernel_packages,
    nvidia_branches,
    pacman,
    pamac,
    pci,
    privileged,
    running_system,
    target_root,
    term,
)
from core.i18n import _
from core.subprocess_env import CommandError


def _nonfree(args: argparse.Namespace) -> bool:
    if getattr(args, "free", False):
        return False
    if getattr(args, "from_cmdline", False):
        # mhwd-live's default: an absent driver= means nonfree
        if (
            running_system.cmdline_value("driver", running_system.cmdline_args())
            == "free"
        ):
            return False
        # The installer on live media: the NVIDIA driver this live boot gave
        # up on would fail the installed system's first boot the same way.
        # The fallback must have held: a second NVIDIA card the driver still
        # drives keeps it. On stderr, out of plan --json's document.
        if (
            getattr(args, "root", None)
            and gpu_fallback.recorded() is not None
            and not gpu_fallback.nvidia_in_use(pci.scan_pci())
        ):
            term.show(
                term.warn(
                    _(
                        "The NVIDIA driver failed in this live session: installing the open source drivers"
                    )
                ),
                sys.stderr,
            )
            return False
    return True


# Set for the pacman transactions of a switch this program runs itself: the
# package hook leaves the set-up to it, which follows the last transaction.
# Between a removal and the install after it, the hook would clear the GPU mode.
SETUP_FOLLOWS = "BDM_GPU_SETUP_FOLLOWS"


def _run_pacman(command: list[str]) -> bool:
    return term.run_shown(command, **{SETUP_FOLLOWS: "1"})


def plan_from_options(
    args: argparse.Namespace, installed: dict[str, str], kernels: list[str]
) -> gpu_plan.GpuPlan:
    """Raises ValueError when --nvidia-branch does not drive the GPU."""
    offered = pacman.repositories(target_root.pacman_root(args), args.pmconfig).packages
    return gpu_plan.build_plan(
        pci.scan_pci(),
        kernels,
        offered,
        nonfree=_nonfree(args),
        virtualization=running_system.detect_virtualization(),
        chips=nvidia_branches.load_supported_gpus(),
        installed=installed,
        nvidia_branch=args.nvidia_branch,
        wayland_only=running_system.no_x11_session(target_root.target_root(args)),
        kernel_metas=kernel_packages.kernel_metapackages_in_step(installed, offered),
    )


def _removal_refused(blocked: set[str], branch: str | None) -> bool:
    """Packages outside the NVIDIA driver need it (CUDA): pacman refuses to
    break them and Pamac would remove them too, so the switch to nouveau
    stops and names them."""
    if blocked:
        term.show_error(
            _(
                "These packages need the NVIDIA driver: {packages}. Remove them "
                "first, or keep NVIDIA {branch} with --nvidia-branch {branch}."
            ).format(packages=" ".join(sorted(blocked)), branch=branch)
        )
    return bool(blocked)


def _pacman_remove(
    packages: list[str], mode: str, args: argparse.Namespace
) -> list[str]:
    cmd = ["pacman", mode, "--noconfirm"]
    if getattr(args, "pmconfig", None):
        cmd += ["--config", str(args.pmconfig)]
    if target_root.pacman_root(args):
        cmd += ["--root", str(target_root.pacman_root(args))]
    return cmd + packages


def _sync_offline_repository(args: argparse.Namespace) -> bool:
    """The offline repository ships only mhwd.db.tar.gz next to its packages:
    pacman must sync it before it can list or install from it. The
    configuration names no other repository, so nothing else is refreshed."""
    if not getattr(args, "pmconfig", None):
        return True
    cmd = ["pacman", "-Sy", "--noconfirm", "--config", str(args.pmconfig)]
    if target_root.pacman_root(args):
        cmd += ["--root", str(target_root.pacman_root(args))]
    return _run_pacman(cmd)


def _fall_back_if_driverless(reason: str) -> None:
    """After a failed install on the running system: only a card left with no
    driver at all needs nouveau; a working NVIDIA driver is left alone."""
    try:
        broken = gpu_fallback.failed_nvidia(
            nvidia_branches.installed_branch(pacman.installed_versions())
        )
    except CommandError as error:
        term.show_error(str(error))
        # The branch only decides while the driver has another card.
        devices = pci.scan_pci()
        in_use = gpu_fallback.nvidia_in_use(devices)
        broken = [] if in_use else gpu_fallback.undriven_nvidia(devices)
    if broken:
        gpu_fallback.fall_back(reason)
    gpu_fallback.hide_unused_nvidia_vulkan(pci.scan_pci())


def install_with_pacman(args: argparse.Namespace) -> int:
    # --no-load: this root is a chroot of another system, not the running one.
    running = target_root.pacman_root(args) is None and not args.no_load
    try:
        return _install_and_set_up(args, running)
    except CommandError as error:
        term.show_error(str(error))
        if running:
            _fall_back_if_driverless("the package lists could not be read")
        return term.EXIT_FAILED


def _install_and_set_up(args: argparse.Namespace, running: bool) -> int:
    root = target_root.target_root(args)
    pacman_root = target_root.pacman_root(args)
    if not _sync_offline_repository(args):
        term.show_error(_("Reading the offline repository failed."))
        if running:
            _fall_back_if_driverless("the offline driver repository could not be read")
        return term.EXIT_FAILED
    installed = pacman.installed_versions(pacman_root)
    kernels = kernel_packages.installed_kernels(root)
    try:
        plan = plan_from_options(args, installed, kernels)
    except ValueError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    gpu_report.describe_plan(plan)
    nvidia = bool(plan.nvidia and plan.nvidia.branch)

    # Nothing is touched when the driver cannot be complete: a userspace
    # without a module (or the reverse) is a black screen, not a driver.
    missing = gpu_plan.essential_missing(plan)
    if missing:
        term.show_error(
            _("NVIDIA driver packages missing from the repositories: {}").format(
                " ".join(missing)
            )
        )
        if running:
            _fall_back_if_driverless("the NVIDIA driver is not in the repositories")
        return term.EXIT_FAILED

    # Download first: the old branch only goes once the new one is at hand.
    if plan.install:
        download = gpu_plan.pacman_install_command(
            plan.install, args.pmconfig, pacman_root
        )
        download[1] = "-Sw"
        if not _run_pacman(download):
            term.show_error(_("Downloading the drivers failed."))
            if running and nvidia:
                _fall_back_if_driverless("the NVIDIA driver could not be downloaded")
            return term.EXIT_FAILED

    replaced, blocked = gpu_plan.packages_to_replace(
        plan, installed, kernels, pacman_root
    )
    declined = plan.nvidia.declined if plan.nvidia else None
    if _removal_refused(blocked, declined):
        return term.EXIT_FAILED
    if replaced:
        term.show(term.step(_("Replacing: {}").format(" ".join(replaced))))
        # -dd: the new branch provides nvidia-utils again right after. Without
        # one (nouveau) nothing may break, and no dependency goes after it:
        # a kernel installed as one is the target's only kernel.
        mode = "-Rdd" if nvidia else "-Rn"
        if not _run_pacman(_pacman_remove(replaced, mode, args)):
            term.show_error(_("Removing the installed NVIDIA driver failed."))
            return term.EXIT_FAILED

    if plan.install and not _run_pacman(
        gpu_plan.pacman_install_command(plan.install, args.pmconfig, pacman_root)
    ):
        term.show_error(_("Installing the drivers failed."))
        if replaced:
            term.show(
                term.step(
                    _("Restoring the previous NVIDIA driver from the package cache")
                )
            )
            restore = gpu_plan.pacman_install_command(
                replaced, args.pmconfig, pacman_root
            )
            if not _run_pacman(restore):
                term.show_error(
                    _(
                        "Could not put back: {}. Install them again with pacman -S."
                    ).format(" ".join(replaced))
                )
                if running:
                    _fall_back_if_driverless("the NVIDIA driver could not be put back")
        elif running and nvidia:
            _fall_back_if_driverless("the NVIDIA driver could not be installed")
        return term.EXIT_FAILED

    try:
        # SETUP_FOLLOWS kept the package hook from clearing the removed
        # driver's files.
        left = installed.keys() - set(replaced)
        if replaced and not nvidia and not gpu_setup.clean_up_nvidia(root, left):
            return term.EXIT_FAILED
        if not gpu_setup.set_up(plan, root, load=running):
            return term.EXIT_FAILED
    except OSError as error:
        term.show_error(str(error))
        return term.EXIT_FAILED
    term.show_done(_("Graphics drivers ready."))
    return term.EXIT_OK


def uses_pacman(args: argparse.Namespace) -> bool:
    """Live media, the installer and a chroot (--no-load) install with
    pacman; an installed system goes through Pamac."""
    return (
        bool(args.root or args.pmconfig)
        or getattr(args, "no_load", False)
        or running_system.LIVE_MARKER.exists()
    )


def _configure_as_root(load: bool = True) -> int:
    if privileged.is_root():
        return gpu_setup.configure(load)
    command = ["gpu", "configure"]
    if not load:
        command.append("--no-load")
    return privileged.elevate(command)


def install_with_pamac(args: argparse.Namespace) -> int:
    """The plan's packages, and the other NVIDIA branch's out, in one Pamac
    transaction as the calling user; then the system files as root."""
    installed = pacman.installed_versions()
    kernels = kernel_packages.installed_kernels()
    if not _nonfree(args) and nvidia_branches.installed_branch(installed):
        # Open source drivers only cannot hold while the proprietary one stays:
        # its module loads at the next boot.
        term.show_error(
            _(
                "The NVIDIA proprietary driver is installed: remove it first with "
                "'big-drivers gpu remove'."
            )
        )
        return term.EXIT_USAGE
    try:
        plan = plan_from_options(args, installed, kernels)
    except ValueError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    gpu_report.describe_plan(plan)
    # Nothing is touched when the driver cannot be complete: a userspace
    # without a module (or the reverse) is a black screen, not a driver.
    missing = gpu_plan.essential_missing(plan)
    if missing:
        term.show_error(
            _("NVIDIA driver packages missing from the repositories: {}").format(
                " ".join(missing)
            )
        )
        return term.EXIT_FAILED
    replaced, blocked = gpu_plan.packages_to_replace(plan, installed, kernels)
    declined = plan.nvidia.declined if plan.nvidia else None
    if _removal_refused(blocked, declined):
        return term.EXIT_FAILED
    request = []
    if declined and replaced:
        # nouveau instead of the driver: no dependency left unused goes with
        # it, whatever Pamac's settings say (a kernel installed as one).
        request = ["remove", "--no-orphans", *replaced]
        if plan.install:
            request += ["--install", *plan.install]
    elif plan.install:
        request = ["install", *plan.install]
        if replaced:
            request += ["--remove", *replaced]
    if request:
        code = pamac.run(request)
        if code != 0:
            pamac.report_failure(
                installed,
                _("Installing the drivers failed (Pamac exit code {}).").format(code),
            )
            return term.EXIT_FAILED
    # An open source plan loads no NVIDIA module, even one installed before.
    return _configure_as_root(load=_nonfree(args))


def remove() -> int:
    """The NVIDIA proprietary driver out through Pamac, as the calling user;
    the package hook clears its files inside the transaction."""
    installed = pacman.installed_versions()
    packages = nvidia_branches.nvidia_removal(
        installed, kernel_packages.installed_kernels()
    )
    if not packages:
        term.show(term.info(_("The NVIDIA proprietary driver is not installed")))
        return term.EXIT_OK
    if running_system.LIVE_MARKER.exists():
        # Live media stay on pacman, as root, like gpu install there.
        if not privileged.is_root():
            return privileged.elevate(["gpu", "remove"])
        no_target = argparse.Namespace(root=None, pmconfig=None)
        # No -s: a kernel installed as a dependency of its module package
        # would go too.
        if not _run_pacman(_pacman_remove(packages, "-Rn", no_target)):
            term.show_error(_("Removing the NVIDIA driver failed."))
            return term.EXIT_FAILED
        return gpu_setup.configure()
    code = pamac.run(["remove", "--no-orphans", *packages])
    if code != 0:
        pamac.report_failure(
            installed,
            _("Removing the NVIDIA driver failed (Pamac exit code {}).").format(code),
        )
        return term.EXIT_FAILED
    return term.EXIT_OK
