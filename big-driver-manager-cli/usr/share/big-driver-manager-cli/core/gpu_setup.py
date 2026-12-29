"""System files, modules and services brought in line with the graphics driver
installed: after an install, from the package hook and on every boot."""

from __future__ import annotations

import subprocess
from collections.abc import Collection
from pathlib import Path

from core import (
    gpu_fallback,
    gpu_mode,
    gpu_plan,
    initramfs,
    kernel_packages,
    mhwd_leftovers,
    nvidia_branches,
    pacman,
    pci,
    running_system,
    system_files,
    term,
)
from core.i18n import _
from core.subprocess_env import CommandError


def _integrated_mode(root: Path) -> bool:
    """NVIDIA is meant to stay off: recorded, or asked for on a live boot."""
    if gpu_mode.read_mode(root) == "integrated":
        return True
    return (
        running_system.LIVE_MARKER.exists()
        and gpu_mode.requested_mode(running_system.cmdline_args()) == "integrated"
    )


def set_up(plan: gpu_plan.GpuPlan, root: Path, load: bool = True) -> bool:
    """The system files, module and services of the drivers just installed;
    False when the initramfs could not be rebuilt without the fallback, or
    when nouveau, kept instead of the NVIDIA driver, did not take the card."""
    for path in system_files.write_files(plan.files, root):
        term.show(term.info(_("Wrote {}").format(path)))
    # Any driver installed: the earlier fallbacks give it its chance again.
    rebuilt = gpu_fallback.let_nvidia_try_again(root)

    # The running system (live session, GUI): load the new driver now, as
    # mhwd did, and make sure it took the card before anything else; another
    # root boots it later. A module that does not load now is not fatal: the
    # next boot loads it.
    if load and root == Path("/") and not _integrated_mode(root):
        commands = plan.load
        nvidia = bool(plan.nvidia and plan.nvidia.branch)
        if nvidia and gpu_fallback.nouveau_drives(pci.scan_pci()):
            # The session draws on nouveau, which keeps the card until then.
            term.show(
                term.info(
                    _(
                        "nouveau drives the NVIDIA GPU in this session: the "
                        "NVIDIA driver takes it at the next boot"
                    )
                )
            )
            commands = [
                c for c in commands if c[-1] not in nvidia_branches.KERNEL_MODULES
            ]
            nvidia = False
        _load_modules(commands)
        if nvidia:
            gpu_fallback.verify_nvidia(plan.nvidia.branch)
        elif plan.nvidia and plan.nvidia.declined:
            rebuilt = _hand_to_nouveau(plan.nvidia.declined) and rebuilt
    _enable_services(plan, root)
    # The package hook too, which loads nothing: the next login reads it. A
    # chroot's sessions are not this system's.
    if root == Path("/") and not running_system.in_chroot():
        gpu_fallback.hide_unused_nvidia_vulkan(pci.scan_pci())
    return rebuilt


def _hand_to_nouveau(branch: str) -> bool:
    """The plan keeps nouveau on live media, the one running system gpu
    install drives with pacman: nouveau takes the NVIDIA cards now, with
    modesetting, before the display manager starts (the proprietary boot
    entry's nouveau.modeset=0 kept it off for the NVIDIA driver). False when
    it did not."""
    gpu_fallback.settle()
    if gpu_fallback.nouveau_drives(pci.scan_pci()):
        return True
    gpu_fallback.fall_back(
        f"NVIDIA {branch} has no Wayland support and no X11 session is installed"
    )
    if gpu_fallback.nouveau_drives(pci.scan_pci()):
        return True
    term.show_error(_("nouveau did not take the NVIDIA GPU."))
    return False


def _module_exists(name: str) -> bool:
    """The running kernel has the module: its own package or a DKMS build."""
    try:
        result = subprocess.run(
            ["modinfo", "-F", "filename", name], capture_output=True, check=False
        )
    except OSError:
        return False
    return result.returncode == 0


def _load_modules(commands: list[list[str]]) -> None:
    """The plan's commands for the drivers the running kernel has a module
    for. The plan recommends drivers: without wl, unloading the open Broadcom
    drivers would leave the card with none."""
    missing = {c[-1] for c in commands if "-r" not in c and not _module_exists(c[-1])}
    if "wl" in missing:
        missing.update(gpu_plan.BROADCOM_OPEN_MODULES)
    for cmd in (c for c in commands if c[-1] not in missing):
        # Unloading a module that is not loaded "fails" too: not news.
        if not term.run_shown(cmd) and "-r" not in cmd:
            term.show_note(
                _("{} failed; it loads on the next boot").format(" ".join(cmd))
            )


def _enable_services(plan: gpu_plan.GpuPlan, root: Path) -> None:
    # One unit at a time, and never fatal: a service missing from the
    # repositories must not cost the rest of the setup.
    for unit in plan.services:
        if not term.run_shown(
            gpu_plan.enable_units_command(
                [unit], root, running_system.LIVE_MARKER.exists()
            )
        ):
            term.show_note(_("{} could not be enabled").format(unit))


def apply_mode(mode: str, root: Path, live: bool, rebuild: bool = True) -> int:
    """``rebuild=False`` only marks the initramfs rebuild as owed."""
    try:
        change = gpu_mode.apply_mode(mode, pci.scan_pci(), root)
    except gpu_mode.GpuModeError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    for path in change.written:
        term.show(term.info(_("Wrote {}").format(f"/{path}")))
    for path in change.removed:
        term.show(term.info(_("Removed {}").format(f"/{path}")))
    if change.services:
        term.run_shown(gpu_plan.enable_units_command(change.services, root, live))
    if mode == "integrated" and root == Path("/"):
        # Already loaded this boot (the live session installs and loads the
        # driver first): unload now, the blacklist takes over from here.
        term.run_shown(["modprobe", "-r", *nvidia_branches.KERNEL_MODULES])
    # The live system boots an initramfs from the medium; another root is the
    # installer's job.
    if live or root != Path("/"):
        if change.needs_initramfs:
            term.show_note(_("The initramfs is not rebuilt here"))
    elif rebuild:
        if not initramfs.rebuild(change.needs_initramfs):
            return term.EXIT_FAILED
    elif change.needs_initramfs:
        initramfs.owe_rebuild()
    for note in change.notes:
        term.show_note(note)
    term.show_done(_("GPU mode: {}").format(term.bold(change.mode)))
    return term.EXIT_OK


def configure(load: bool = True) -> int:
    """Make the system files match the installed packages: those of the
    installed NVIDIA branch, or none of NVIDIA's; then the plan's services."""
    installed = pacman.installed_versions()
    branch = nvidia_branches.installed_branch(installed)
    if branch and not pci.nvidia_gpus(pci.scan_pci()):
        # The driver without its card (CUDA, an external GPU unplugged): its
        # files wait for the card, untouched.
        term.show(term.info(_("No NVIDIA GPU in this computer: nothing to set up.")))
        return term.EXIT_OK
    try:
        # No package is chosen here, so the repositories are not read.
        plan = gpu_plan.build_plan(
            pci.scan_pci(),
            kernel_packages.installed_kernels(),
            repo=(),
            virtualization=running_system.detect_virtualization(),
            chips=nvidia_branches.load_supported_gpus(),
            installed=installed,
            nvidia_branch=branch,
            wayland_only=running_system.no_x11_session(),
        )
    except ValueError as error:
        term.show_error(
            _("The installed NVIDIA driver cannot be set up: {}").format(error)
        )
        return term.EXIT_FAILED
    if branch:
        if not set_up(plan, Path("/"), load):
            return term.EXIT_FAILED
        term.show_done(_("Graphics drivers ready."))
        return term.EXIT_OK
    cleaned = clean_up_nvidia(Path("/"), installed)
    if load:
        # The plan recommends an NVIDIA branch nobody installed: its module
        # stays out, the rest (Broadcom's wl) loads.
        _load_modules([c for c in plan.load if c != ["modprobe", "nvidia_drm"]])
    _enable_services(plan, Path("/"))
    if not cleaned:
        return term.EXIT_FAILED
    term.show_done(
        _("No NVIDIA proprietary driver installed: its settings are removed.")
    )
    return term.EXIT_OK


def clean_up_nvidia(root: Path, installed: Collection[str]) -> bool:
    """The NVIDIA driver's own files, mhwd's NVIDIA settings, the GPU mode and
    the nouveau fallback; False when the initramfs that still holds them could
    not be rebuilt."""
    files = [
        gpu_plan.NVIDIA_MODULES_LOAD,
        gpu_plan.NVIDIA_POWER_MODPROBE,
        gpu_plan.NVIDIA_POWER_UDEV,
    ]
    for relative in system_files.remove_files(root, files):
        term.show(term.info(_("Removed {}").format(root / relative)))
    mhwd = mhwd_leftovers.clear_nvidia(root, installed)
    for relative in mhwd:
        done = _("Wrote {}") if (root / relative).exists() else _("Removed {}")
        term.show(term.info(done.format(root / relative)))
    change = gpu_mode.clear_mode(root)
    for relative in change.removed:
        term.show(term.info(_("Removed {}").format(root / relative)))
    in_initramfs = gpu_fallback.lift_persisted(root)
    if running_system.LIVE_MARKER.exists():
        return True
    return initramfs.rebuild(change.needs_initramfs or in_initramfs or bool(mhwd), root)


def boot() -> int:
    """Before the display manager and user managers: keep hybrid machines
    in their mode."""
    live = running_system.LIVE_MARKER.exists()
    devices = pci.scan_pci()
    # The proprietary driver is installed and allowed: it must have taken the
    # card by now (modules-load.d, udev), or the display manager would start
    # on a card nobody drives. Every login waits for this unit, so pacman is
    # asked only about an NVIDIA card left without a driver.
    integrated = gpu_mode.read_mode() == "integrated"
    status, unread = term.EXIT_OK, None
    if not integrated and gpu_fallback.undriven_nvidia(devices):
        try:
            branch = nvidia_branches.installed_branch(pacman.installed_versions())
        except CommandError as error:
            branch, unread = None, error
        if branch:
            gpu_fallback.verify_nvidia(branch)
            devices = pci.scan_pci()
    if pci.is_hybrid(devices):
        requested = gpu_mode.requested_mode(running_system.cmdline_args())
        if requested and live:
            status = apply_mode(requested, Path("/"), live)
        elif gpu_mode.read_mode() is None:
            # The unit's time limit would stop mkinitcpio halfway.
            status = apply_mode("hybrid", Path("/"), live, rebuild=False)
        # The mode may have unloaded the NVIDIA driver.
        devices = pci.scan_pci()
    gpu_fallback.hide_unused_nvidia_vulkan(devices)
    if unread:
        # Whether the NVIDIA driver should have the card stays unknown: the
        # failed unit says so instead of passing for a computer without it.
        term.show_error(str(unread))
        return term.EXIT_FAILED
    return status


def check_kernels() -> int:
    """After a kernel is installed: pacman cannot install from inside its own
    transaction, so say which package the new kernel still needs. Silent on
    machines without the NVIDIA proprietary driver. Never fails."""
    try:
        return _check_modules()
    except CommandError as error:
        term.show_note(str(error))
        return term.EXIT_OK


def _check_modules() -> int:
    installed = pacman.installed_versions()
    branch = nvidia_branches.installed_branch(installed)
    cards = pci.nvidia_gpus(pci.scan_pci())
    if not branch or not cards:
        return term.EXIT_OK
    chips = nvidia_branches.load_supported_gpus()
    supported = [
        d for d in cards if nvidia_branches.supports(branch, d, chips)
    ] or cards
    try:
        plan = gpu_plan.build_plan(
            supported,
            kernel_packages.installed_kernels(),
            pacman.repositories().packages,
            chips=chips,
            installed=installed,
            nvidia_branch=branch,
        )
    except ValueError as error:
        term.show_note(
            _("The installed NVIDIA driver cannot be set up: {}").format(error)
        )
        return term.EXIT_OK
    missing = gpu_plan.kernel_packages_missing(plan, installed)
    if missing:
        term.show_note(
            _(
                "A kernel has no NVIDIA driver module yet; it would start "
                "without the NVIDIA driver."
            )
        )
        # gpu install plans for every card, and takes what the repositories have.
        if supported == cards and not set(missing) & set(plan.unavailable):
            term.show(
                "  "
                + _("Install it with: {}").format(
                    term.style("big-drivers gpu install", "cyan")
                )
            )
        term.show("  " + term.dim("(" + " ".join(missing) + ")"))
    return term.EXIT_OK
