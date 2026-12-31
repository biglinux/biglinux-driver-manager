"""System files, modules and services brought in line with the graphics driver
installed: after an install, from the package hook and on every boot."""

from __future__ import annotations

import subprocess
from collections.abc import Collection, Iterable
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
        branch = plan.branch
        if branch and gpu_fallback.nouveau_drives(pci.scan_pci()):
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
            branch = None
        _load_modules(commands)
        if branch:
            gpu_fallback.verify_nvidia(branch.name)
        elif plan.nvidia and not plan.branch:
            rebuilt = _hand_to_nouveau() and rebuilt
    _enable_services(plan.services, root)
    # The package hook too, which loads nothing: the next login reads it. A
    # chroot's sessions are not this system's.
    if root == Path("/") and not running_system.in_chroot():
        gpu_fallback.hide_unused_nvidia_vulkan(pci.scan_pci())
    return rebuilt


def _hand_to_nouveau() -> bool:
    """No NVIDIA branch drives the card, on live media, the one running system
    gpu install drives with pacman: nouveau takes it now, with modesetting,
    before the display manager starts (the proprietary boot entry's
    nouveau.modeset=0 kept it off for the NVIDIA driver). False when it did
    not."""
    cmdline = running_system.cmdline_args()
    if "nomodeset" in cmdline or running_system.module_refused("nouveau", cmdline):
        return True  # kept out on purpose
    gpu_fallback.settle()
    if gpu_fallback.nouveau_drives(pci.scan_pci()):
        return True
    for cmd in gpu_fallback.fallback_commands(cmdline):
        term.run_shown(cmd)
    gpu_fallback.settle()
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
                _("{} failed; the driver loads on the next boot").format(" ".join(cmd))
            )


def _enable_services(units: Iterable[str], root: Path) -> None:
    # One unit at a time, and never fatal: a service missing from the
    # repositories must not cost the rest of the setup.
    for unit in units:
        if not term.run_shown(
            gpu_plan.enable_units_command(
                [unit], root, running_system.LIVE_MARKER.exists()
            )
        ):
            term.show_note(_("{} could not be enabled").format(unit))


def _cut_short(error: OSError, root: Path) -> int:
    """A file could not be written or removed. Others may have changed before
    it, and nothing in them tells that the initramfs is stale."""
    term.show_error(str(error))
    if root == Path("/") and not running_system.LIVE_MARKER.exists():
        initramfs.owe_rebuild()
    return term.EXIT_FAILED


def _require_nvidia_driver(root: Path) -> None:
    """Without it nouveau drives the card, and a mode that steers NVIDIA's
    modules changes nothing."""
    if not nvidia_branches.installed_driver(pacman.installed_versions(root)):
        raise gpu_mode.GpuModeError(_("The NVIDIA proprietary driver is not installed"))


def apply_mode(mode: str, root: Path, live: bool, rebuild: bool = True) -> int:
    """``rebuild=False`` only marks the initramfs rebuild as owed."""
    devices = pci.scan_pci()
    try:
        if mode != "hybrid" and pci.is_hybrid(devices):
            _require_nvidia_driver(root)
        change = gpu_mode.apply_mode(mode, devices, root)
    except gpu_mode.GpuModeError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    except CommandError as error:
        term.show_error(str(error))
        return term.EXIT_FAILED
    except OSError as error:
        return _cut_short(error, root)
    # The live system boots the initramfs of its medium.
    rebuild = rebuild and not (live and root == Path("/"))
    if change.needs_initramfs and root == Path("/") and not live:
        # Before what follows, which may be cut short.
        initramfs.owe_rebuild()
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
    if rebuild and not initramfs.rebuild(change.needs_initramfs, root):
        return term.EXIT_FAILED
    for note in change.notes:
        term.show_note(note)
    term.show_done(_("GPU mode: {}").format(term.bold(change.mode)))
    return term.EXIT_OK


def configure(load: bool = True) -> int:
    """Make the system files match the installed packages: those of the
    installed NVIDIA branch, or none of NVIDIA's; then the plan's services."""
    try:
        return _configure(load)
    except OSError as error:
        return _cut_short(error, Path("/"))


def _configure(load: bool) -> int:
    installed = pacman.installed_versions()
    devices = pci.scan_pci()
    branch = nvidia_branches.installed_branch(installed)
    # The driver without its card (CUDA, an external GPU unplugged): its files
    # wait for the card, untouched.
    waits_for_card = branch is not None and not pci.nvidia_gpus(devices)
    if waits_for_card:
        term.show(term.info(_("No NVIDIA GPU in this computer: nothing to set up.")))
        branch = None
    try:
        # No package is chosen here, so the repositories are not read.
        plan = gpu_plan.build_plan(
            devices,
            kernel_packages.installed_kernels(),
            repo=(),
            virtualization=running_system.detect_virtualization(),
            chips=nvidia_branches.load_supported_gpus(),
            installed=installed,
            nvidia_branch=branch,
        )
    except ValueError as error:
        term.show_error(
            _("The installed NVIDIA driver cannot be set up: {}").format(error)
        )
        return term.EXIT_FAILED
    if branch:
        ready = set_up(plan, Path("/"), load)
    else:
        # A dropped branch that still has its module keeps its settings until
        # the package that replaces it arrives.
        ready = (
            waits_for_card
            or nvidia_branches.dropped_branch_in_use(installed)
            or clean_up_nvidia(Path("/"), installed)
        )
        if load:
            # The plan recommends an NVIDIA branch nobody installed: its module
            # stays out, the rest (Broadcom's wl) loads.
            _load_modules([c for c in plan.load if c != ["modprobe", "nvidia_drm"]])
        _enable_services(plan.services, Path("/"))
    if not ready:
        return term.EXIT_FAILED
    term.show_done(_("Graphics drivers ready."))
    return term.EXIT_OK


def enable_guest_services() -> int:
    """Those of the guest tools for this kind of virtual machine, which their
    packages leave off."""
    kind = running_system.detect_virtualization()
    if kind in gpu_plan.VM_GUESTS:
        _packages, units = gpu_plan.VM_GUESTS[kind]
        _enable_services(units, Path("/"))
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


def _replace_dropped(branch: str, installed: Collection[str]) -> int:
    """Give the card to nouveau when the dropped NVIDIA *branch* did not take
    it. Its userspace blacklists nouveau, so nothing else loads it."""
    if "bumblebee" in installed and _module_exists("nvidia"):
        # Bumblebee leaves the card without a driver until a program needs it.
        return term.EXIT_OK
    root, status = Path("/"), term.EXIT_OK
    try:
        if mhwd_leftovers.clear_nvidia(root, installed):
            initramfs.owe_rebuild()
    except OSError as error:
        status = _cut_short(error, root)
    gpu_fallback.verify_nvidia(branch)
    return status


def boot() -> int:
    """Before the display manager and user managers: keep hybrid machines
    in their mode."""
    live = running_system.LIVE_MARKER.exists()
    devices = pci.scan_pci()
    mode = gpu_mode.read_mode()
    undriven = mode != "integrated" and gpu_fallback.undriven_nvidia(devices)
    lacks_files = mode is not None and not gpu_mode.is_complete(mode)
    status, installed, branch, unread = term.EXIT_OK, {}, None, None
    # Every login waits for this unit, so pacman is asked only when the driver
    # matters: an NVIDIA card without one, or a mode to finish.
    if undriven or lacks_files:
        try:
            installed = pacman.installed_versions()
            branch = nvidia_branches.installed_branch(installed)
        except CommandError as error:
            unread = error
    if undriven and branch:
        # Installed and allowed, it must have taken the card by now
        # (modules-load.d, udev), or the display manager would start on a card
        # nobody drives.
        gpu_fallback.verify_nvidia(branch)
        devices = pci.scan_pci()
    elif undriven and (dropped := nvidia_branches.dropped_branch(installed)):
        status = _replace_dropped(dropped, installed)
        devices = pci.scan_pci()
    if pci.is_hybrid(devices):
        requested = gpu_mode.requested_mode(running_system.cmdline_args())
        if requested and live:
            status = apply_mode(requested, Path("/"), live) or status
        elif mode is None or (lacks_files and not unread):
            # The other modes need the driver. The unit's time limit would stop
            # mkinitcpio halfway.
            driver = nvidia_branches.installed_driver(installed)
            kept = mode if mode and driver else "hybrid"
            status = apply_mode(kept, Path("/"), live, rebuild=False) or status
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
