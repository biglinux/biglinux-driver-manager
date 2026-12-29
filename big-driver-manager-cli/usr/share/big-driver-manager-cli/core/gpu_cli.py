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
import fcntl
import json
import os
import stat
import subprocess
import sys
import time
from collections.abc import Collection
from pathlib import Path

from core import (
    gpu,
    gpu_fallback,
    gpu_mode,
    pacman,
    pamac,
    privileged,
    term,
)
from core.i18n import _
from core.privileged import is_root
from core.subprocess_env import CommandError

LIVE_MARKER = Path("/livefs-pkgs.txt")
# The live medium's marker seen from a chroot it opened (the installer's
# target, a rescue chroot), through PID 1's root: readable by root only.
HOST_LIVE_MARKER = Path("/proc/1/root") / LIVE_MARKER.relative_to("/")
OFFLINE_PACMAN_CONFIG = Path("/opt/mhwd/pacman-mhwd.conf")
KERNEL_CMDLINE = Path("/proc/cmdline")


def add_parser(verbs: argparse._SubParsersAction) -> None:
    parser = verbs.add_parser("gpu", help=_("graphics drivers (replaces mhwd)"))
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
            choices=list(gpu.BRANCHES),
            help=_("instead of the recommended NVIDIA driver (must drive the GPU)"),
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

    mode = actions.add_parser(
        "mode", help=_("choose which GPU drives a hybrid machine")
    )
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


# --------------------------------------------------------------------------


def cmdline_args(path: Path = KERNEL_CMDLINE) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").split()
    except OSError:
        return []


def _cmdline_value(key: str, args: list[str]) -> str | None:
    values = [a.split("=", 1)[1] for a in args if a.startswith(key + "=")]
    return values[-1] if values else None


def _nonfree(args: argparse.Namespace) -> bool:
    if getattr(args, "free", False):
        return False
    if getattr(args, "from_cmdline", False):
        # mhwd-live's default: an absent driver= means nonfree
        if _cmdline_value("driver", cmdline_args()) == "free":
            return False
        # The installer on live media: the NVIDIA driver this live boot gave
        # up on would fail the installed system's first boot the same way.
        # The fallback must have held: a second NVIDIA card the driver still
        # drives keeps it. On stderr, out of plan --json's document.
        if (
            getattr(args, "root", None)
            and gpu_fallback.recorded() is not None
            and not gpu_fallback.nvidia_in_use(gpu.scan_pci())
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


def _target_root(args: argparse.Namespace) -> Path:
    return args.root if getattr(args, "root", None) else Path("/")


def _untrusted(path: Path) -> str | None:
    """Why ``path`` could be controlled by someone other than root, or None."""
    try:
        info = os.lstat(path)
    except OSError as error:
        return f"{path}: {error.strerror}"
    if stat.S_ISLNK(info.st_mode):
        return f"{path} is a symbolic link"
    if info.st_uid != 0:
        return f"{path} is not owned by root"
    if info.st_mode & 0o022:
        return f"{path} is writable by group or others"
    return None


# Paths of a target system whose owner decides what runs inside it: pacman
# --root runs install scriptlets and hooks chrooted there, as root.
_ROOT_SKELETON = ("", "etc", "usr", "usr/bin", "usr/lib")
_ROOT_HOOK_DIRS = ("usr/share/libalpm/hooks", "etc/pacman.d/hooks")


def _untrusted_ancestor(path: Path) -> str | None:
    """A directory above ``path`` someone else could swap it out of: owned by
    another user, or writable by others without the sticky bit (/tmp, where
    the installer mounts its target, has it)."""
    for parent in Path(os.path.abspath(path)).parents:
        try:
            info = os.lstat(parent)
        except OSError as error:
            return f"{parent}: {error.strerror}"
        if info.st_uid != 0:
            return f"{parent} is not owned by root"
        if info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX:
            return f"{parent} is writable by group or others"
    return None


def _unresolved(path: Path) -> str | None:
    """A name the kernel resolves through a symbolic link or "..": what is
    checked now need not be what pacman opens later."""
    if ".." in path.parts:
        return f"{path} contains .."
    real = os.path.realpath(path)
    if real != os.path.abspath(path):
        return f"{path} resolves to {real}"
    return None


def _untrusted_mount(path: Path) -> str | None:
    """A mount that ignores setuid bits holds files whose content a user
    decides, whoever owns them: removable media (udisks), FUSE (fusermount),
    /proc (a process's own cmdline), /sys, /dev and /run. The kernel says
    which mount holds the path."""
    try:
        flags = os.statvfs(path).f_flag
    except OSError as error:
        return f"{path}: {error.strerror}"
    if flags & os.ST_NOSUID:
        return f"{path} is on a nosuid mount"
    return None


def _refuse_redirection(args: argparse.Namespace) -> str | None:
    """--root and --pmconfig let pacman install, as root, from a configuration
    and into a tree chosen by the caller. They are honoured only when both are
    root's alone -- the installer's target, the live medium's /opt/mhwd --
    whoever asks (pkexec reaches here too, and so does the installer, which
    the live session starts through pkexec): named without a symbolic link or
    "..", on a mount that honours setuid bits, owned by root up to /; and
    --pmconfig names the live medium's offline repository."""
    root = getattr(args, "root", None)
    if root:
        reason = _unresolved(root) or _untrusted_mount(root)
        reason = reason or _untrusted_ancestor(root)
        for relative in _ROOT_SKELETON:
            reason = reason or _untrusted(root / relative)
        for relative in _ROOT_HOOK_DIRS:
            if not reason and os.path.lexists(root / relative):
                reason = _untrusted(root / relative)
        if reason:
            return f"--root refused: {reason}"
    pmconfig = getattr(args, "pmconfig", None)
    if pmconfig:
        # A configuration's content is what counts, and ownership cannot
        # vouch for it (/proc/PID/cmdline is root's, its text the caller's):
        # only the live medium's offline repository, its one user.
        if Path(os.path.abspath(pmconfig)) != OFFLINE_PACMAN_CONFIG:
            return f"--pmconfig refused: only {OFFLINE_PACMAN_CONFIG} is accepted"
        reason = _unresolved(pmconfig) or _untrusted_mount(pmconfig)
        reason = reason or _untrusted_ancestor(pmconfig)
        for path in (pmconfig, pmconfig.parent):
            reason = reason or _untrusted(path)
        if reason:
            return f"--pmconfig refused: {reason}"
    return None


# Set for the pacman transactions of a switch this program runs itself: the
# package hook leaves the set-up to it, which follows the last transaction.
# Between a removal and the install after it, the hook would clear the GPU mode.
SETUP_FOLLOWS = "BDM_GPU_SETUP_FOLLOWS"


def _run_pacman(command: list[str]) -> bool:
    return term.run_shown(command, **{SETUP_FOLLOWS: "1"})


def _pacman_root(args: argparse.Namespace) -> Path | None:
    root = _target_root(args)
    return root if root != Path("/") else None


def _build_plan(
    args: argparse.Namespace, installed: dict[str, str], kernels: list[str]
) -> gpu.GpuPlan:
    """Raises ValueError when --nvidia-branch does not drive the GPU."""
    offered = pacman.repositories(_pacman_root(args), args.pmconfig).packages
    return gpu.build_plan(
        gpu.scan_pci(),
        kernels,
        offered,
        nonfree=_nonfree(args),
        virtualization=gpu.detect_virtualization(),
        chips=gpu.load_supported_gpus(),
        installed=installed,
        nvidia_branch=args.nvidia_branch,
        wayland_only=gpu.no_x11_session(_target_root(args)),
        kernel_metas=gpu.kernel_metapackages_in_step(installed, offered),
    )


def installed_nvidia_packages(
    installed: Collection[str], kernels: list[str]
) -> list[str]:
    """Every installed package of any NVIDIA branch."""
    names: set[str] = set()
    for branch in gpu.BRANCHES.values():
        names.update(gpu.branch_packages(branch, installed, kernels))
    return sorted(names)


def nvidia_removal(installed: Collection[str], kernels: list[str]) -> list[str]:
    """What removing the NVIDIA proprietary driver takes: every package of
    any branch, and nvidia-prime, which depends on nvidia-utils."""
    packages = installed_nvidia_packages(installed, kernels)
    if packages and "nvidia-prime" in installed:
        packages.append("nvidia-prime")
    return packages


def packages_to_replace(
    plan: gpu.GpuPlan,
    installed: Collection[str],
    kernels: list[str],
    pacman_root: Path | None = None,
) -> tuple[list[str], set[str]]:
    """NVIDIA packages installed now that the plan does not keep: another
    branch, or the other module flavour (open/proprietary) of the same one.
    They conflict with the plan's packages, and pacman --noconfirm answers
    no to removing a conflicting package, so they go first. A plan that
    declines the only branch for nouveau keeps none of them.

    With them, the installed packages outside them that removing them would
    break (CUDA), which stop the switch. Only the switch to nouveau leaves
    nothing in their place, so only it asks pacman."""
    if not (plan.nvidia and plan.nvidia.declined):
        if not (plan.nvidia and plan.nvidia.branch):
            return [], set()
        # What the plan wants, installed already or not (a lib32 package whose
        # multilib repository is gone is wanted, not something to remove).
        keep = set(plan.install) | set(plan.wanted)
        installed_now = installed_nvidia_packages(installed, kernels)
        return [p for p in installed_now if p not in keep], set()
    packages = nvidia_removal(installed, kernels)
    if not packages:
        return [], set()
    # The branch's own dependents (opencl-nvidia-470xx) go with it.
    broken = pacman.removal_breaks(packages, pacman_root)
    while broken and (
        dependents := sorted(n for n in broken if plan.nvidia.declined in n)
    ):
        packages = packages + dependents
        broken = pacman.removal_breaks(packages, pacman_root)
    return packages, broken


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


def essential_missing(plan: gpu.GpuPlan) -> list[str]:
    """NVIDIA packages the repositories lack and the driver cannot work
    without: its userspace, and a module (or DKMS and headers) per kernel."""
    if not (plan.nvidia and plan.nvidia.branch):
        return []
    branch = gpu.BRANCHES[plan.nvidia.branch]
    essential = {branch.utils[0], branch.dkms, branch.open_dkms}
    return [
        name
        for name in plan.unavailable
        if name in essential
        or any(name.startswith(kernel + "-") for kernel in plan.kernels)
    ]


_VENDOR_COLORS = {"nvidia": "green", "intel": "blue", "amd": "red"}


def device_name(slot: str) -> str:
    """The card's marketing name from lspci, or "" when lspci cannot tell."""
    try:
        output = subprocess.run(
            ["lspci", "-mm", "-s", slot],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""
    fields = output.split('"')
    # Slot "Class" "Vendor" "Device" ...: the quoted fields are 1, 3, 5
    return fields[5].strip() if len(fields) > 5 else ""


def _yes_no(value: bool) -> str:
    return term.style(_("yes"), "bold", "green") if value else term.dim(_("no"))


def _gpu_rows(gpus: list[dict]) -> list[list[str]]:
    rows = []
    for item in gpus:
        vendor = item["vendor_name"]
        name = device_name(item["slot"]) or f"[{item['vendor']}:{item['device']}]"
        driver = item["driver"]
        tags = []
        if item["boot_vga"]:
            tags.append(term.style(_("boot display"), "cyan"))
        rows.append(
            [
                term.dim(item["slot"]),
                term.style(
                    vendor.upper(), "bold", _VENDOR_COLORS.get(vendor, "magenta")
                ),
                name,
                term.style(driver, "bold", "green")
                if driver
                else term.style(_("no driver"), "bold", "red"),
                " ".join(tags),
            ]
        )
    return rows


def _describe_plan(plan: gpu.GpuPlan) -> None:
    term.show(term.heading(_("Graphics")))
    term.show(
        term.table(_gpu_rows(plan.gpus)) or "  " + term.dim(_("no display controller"))
    )
    term.show("")
    term.show(term.label(_("Kernels"), ", ".join(plan.kernels) or _("none")))
    if plan.virtualization:
        term.show(term.label(_("Virtual machine"), plan.virtualization))
    if plan.nvidia and plan.nvidia.branch:
        flavor = (
            _("open kernel module")
            if plan.nvidia.open_module
            else _("proprietary kernel module")
        )
        term.show(
            term.label(
                _("NVIDIA driver"),
                f"{term.style(plan.nvidia.branch, 'bold', 'green')} ({flavor})",
            )
        )
    term.show(term.label(_("Hybrid"), _yes_no(plan.hybrid)))
    install = " ".join(term.bold(p) for p in plan.install)
    term.show(term.label(_("Install"), install or term.dim(_("nothing"))))
    if plan.unavailable:
        term.show(
            term.label(
                _("Not in the repositories"),
                term.style(" ".join(plan.unavailable), "yellow"),
            )
        )
    for note in plan.notes:
        term.show_note(note)


def _pacman_remove(
    packages: list[str], mode: str, args: argparse.Namespace
) -> list[str]:
    cmd = ["pacman", mode, "--noconfirm"]
    if getattr(args, "pmconfig", None):
        cmd += ["--config", str(args.pmconfig)]
    if _pacman_root(args):
        cmd += ["--root", str(_pacman_root(args))]
    return cmd + packages


def _sync_offline_repository(args: argparse.Namespace) -> bool:
    """The offline repository ships only mhwd.db.tar.gz next to its packages:
    pacman must sync it before it can list or install from it. The
    configuration names no other repository, so nothing else is refreshed."""
    if not getattr(args, "pmconfig", None):
        return True
    cmd = ["pacman", "-Sy", "--noconfirm", "--config", str(args.pmconfig)]
    if _pacman_root(args):
        cmd += ["--root", str(_pacman_root(args))]
    return _run_pacman(cmd)


def _integrated_mode(root: Path) -> bool:
    """NVIDIA is meant to stay off: recorded, or asked for on a live boot."""
    if gpu_mode.read_mode(root) == "integrated":
        return True
    return LIVE_MARKER.exists() and requested_mode(cmdline_args()) == "integrated"


def _fall_back_if_driverless(reason: str) -> None:
    """After a failed install on the running system: only a card left with no
    driver at all needs nouveau; a working NVIDIA driver is left alone."""
    try:
        broken = _failed_nvidia(gpu.installed_branch(pacman.installed_versions()))
    except CommandError as error:
        term.show_error(str(error))
        # The branch only decides while the driver has another card.
        devices = gpu.scan_pci()
        in_use = gpu_fallback.nvidia_in_use(devices)
        broken = [] if in_use else gpu_fallback.undriven_nvidia(devices)
    if broken:
        _fall_back(reason)
    _hide_unused_nvidia_vulkan(gpu.scan_pci())


def _install(args: argparse.Namespace) -> int:
    # --no-load: this root is a chroot of another system, not the running one.
    running = _pacman_root(args) is None and not args.no_load
    try:
        return _install_with_pacman(args, running)
    except CommandError as error:
        term.show_error(str(error))
        if running:
            _fall_back_if_driverless("the package lists could not be read")
        return term.EXIT_FAILED


def _install_with_pacman(args: argparse.Namespace, running: bool) -> int:
    root = _target_root(args)
    pacman_root = _pacman_root(args)
    if not _sync_offline_repository(args):
        term.show_error(_("Reading the offline repository failed."))
        if running:
            _fall_back_if_driverless("the offline driver repository could not be read")
        return term.EXIT_FAILED
    installed = pacman.installed_versions(pacman_root)
    kernels = gpu.installed_kernels(root)
    try:
        plan = _build_plan(args, installed, kernels)
    except ValueError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    _describe_plan(plan)
    nvidia = bool(plan.nvidia and plan.nvidia.branch)

    # Nothing is touched when the driver cannot be complete: a userspace
    # without a module (or the reverse) is a black screen, not a driver.
    missing = essential_missing(plan)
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
        download = gpu.pacman_install_command(plan.install, args.pmconfig, pacman_root)
        download[1] = "-Sw"
        if not _run_pacman(download):
            term.show_error(_("Downloading the drivers failed."))
            if running and nvidia:
                _fall_back_if_driverless("the NVIDIA driver could not be downloaded")
            return term.EXIT_FAILED

    replaced, blocked = packages_to_replace(plan, installed, kernels, pacman_root)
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
        gpu.pacman_install_command(plan.install, args.pmconfig, pacman_root)
    ):
        term.show_error(_("Installing the drivers failed."))
        if replaced:
            term.show(
                term.step(
                    _("Restoring the previous NVIDIA driver from the package cache")
                )
            )
            restore = gpu.pacman_install_command(replaced, args.pmconfig, pacman_root)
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
        if replaced and not nvidia and not _clean_up_nvidia(root, left):
            return term.EXIT_FAILED
        if not _set_up(plan, root, load=running):
            return term.EXIT_FAILED
    except OSError as error:
        term.show_error(str(error))
        return term.EXIT_FAILED
    term.show_done(_("Graphics drivers ready."))
    return term.EXIT_OK


def _set_up(plan: gpu.GpuPlan, root: Path, load: bool = True) -> bool:
    """The system files, module and services of the drivers just installed;
    False when the initramfs could not be rebuilt without the fallback, or
    when nouveau, kept instead of the NVIDIA driver, did not take the card."""
    for path in gpu.write_files(plan.files, root):
        term.show(term.info(_("Wrote {}").format(path)))
    # Any driver installed: the earlier fallbacks give it its chance again.
    rebuilt = _clear_persisted_fallback(root)

    # The running system (live session, GUI): load the new driver now, as
    # mhwd did, and make sure it took the card before anything else; another
    # root boots it later. A module that does not load now is not fatal: the
    # next boot loads it.
    if load and root == Path("/") and not _integrated_mode(root):
        commands = plan.load
        nvidia = bool(plan.nvidia and plan.nvidia.branch)
        if nvidia and gpu_fallback.nouveau_drives(gpu.scan_pci()):
            # The session draws on nouveau, which keeps the card until then.
            term.show(
                term.info(
                    _(
                        "nouveau drives the NVIDIA GPU in this session: the "
                        "NVIDIA driver takes it at the next boot"
                    )
                )
            )
            commands = [c for c in commands if c[-1] not in gpu_fallback.NVIDIA_MODULES]
            nvidia = False
        _load_modules(commands)
        if nvidia:
            _verify_nvidia(plan.nvidia.branch)
        elif plan.nvidia and plan.nvidia.declined:
            rebuilt = _hand_to_nouveau(plan.nvidia.declined) and rebuilt
    _enable_services(plan, root)
    # The package hook too, which loads nothing: the next login reads it. A
    # chroot's sessions are not this system's.
    if root == Path("/") and not gpu.in_chroot():
        _hide_unused_nvidia_vulkan(gpu.scan_pci())
    return rebuilt


def _hand_to_nouveau(branch: str) -> bool:
    """The plan keeps nouveau on live media, the one running system gpu
    install drives with pacman: nouveau takes the NVIDIA cards now, with
    modesetting, before the display manager starts (the proprietary boot
    entry's nouveau.modeset=0 kept it off for the NVIDIA driver). False when
    it did not."""
    _settle()
    if gpu_fallback.nouveau_drives(gpu.scan_pci()):
        return True
    _fall_back(
        f"NVIDIA {branch} has no Wayland support and no X11 session is installed"
    )
    if gpu_fallback.nouveau_drives(gpu.scan_pci()):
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
        missing.update(gpu.BROADCOM_OPEN_MODULES)
    for cmd in (c for c in commands if c[-1] not in missing):
        # Unloading a module that is not loaded "fails" too: not news.
        if not term.run_shown(cmd) and "-r" not in cmd:
            term.show_note(
                _("{} failed; it loads on the next boot").format(" ".join(cmd))
            )


def _enable_services(plan: gpu.GpuPlan, root: Path) -> None:
    # One unit at a time, and never fatal: a service missing from the
    # repositories must not cost the rest of the setup.
    for unit in plan.services:
        if not term.run_shown(
            gpu.enable_units_command([unit], root, LIVE_MARKER.exists())
        ):
            term.show_note(_("{} could not be enabled").format(unit))


def _settle() -> None:
    try:
        subprocess.run(["udevadm", "settle", "--timeout=15"], timeout=20, check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def _fall_back(reason: str) -> bool:
    """Give the NVIDIA card to nouveau (Mesa) instead of a black screen."""
    cmdline = cmdline_args()
    if gpu_fallback.nouveau_forbidden(cmdline):
        term.show_error(
            _(
                "{}, and module_blacklist= on the kernel command line forbids "
                "nouveau: no driver for the NVIDIA GPU this boot"
            ).format(reason)
        )
        return False
    term.show_error(
        _("{}: falling back to nouveau, the open source NVIDIA driver").format(reason)
    )
    for cmd in gpu_fallback.fallback_commands(cmdline):
        term.run_shown(cmd)
    _settle()
    try:
        gpu_fallback.record(reason)
    except OSError:
        pass
    return True


def _supports(
    branch: str | None, card: gpu.PciDevice, chips: dict[str, gpu.NvidiaChip]
) -> bool:
    """The branch drives the card; True without NVIDIA's table to tell."""
    return not chips or branch in gpu.choose_nvidia([card], chips).compatible


def _failed_nvidia(branch: str | None) -> list[gpu.PciDevice]:
    """The NVIDIA cards the installed branch failed to drive. While the driver
    has another card, one the branch does not support is no failure: nouveau
    would take the working card too."""
    devices = gpu.scan_pci()
    undriven = gpu_fallback.undriven_nvidia(devices)
    if not undriven or not gpu_fallback.nvidia_in_use(devices):
        return undriven
    chips = gpu.load_supported_gpus()
    return [d for d in undriven if d.driver or _supports(branch, d, chips)]


def _verify_nvidia(branch: str) -> bool:
    """True when the installed NVIDIA branch drives its cards; otherwise fall
    back."""
    _settle()
    broken = _failed_nvidia(branch)
    if not broken or gpu_fallback.nvidia_forbidden(cmdline_args()):
        return True
    slots = ", ".join(d.slot for d in broken)
    _fall_back(f"the NVIDIA driver did not take the GPU ({slots})")
    return False


def _apply_mode(mode: str, root: Path, live: bool, rebuild: bool = True) -> int:
    """``rebuild=False`` only marks the initramfs rebuild as owed."""
    try:
        change = gpu_mode.apply_mode(mode, gpu.scan_pci(), root)
    except gpu_mode.GpuModeError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    for path in change.written:
        term.show(term.info(_("Wrote {}").format(f"/{path}")))
    for path in change.removed:
        term.show(term.info(_("Removed {}").format(f"/{path}")))
    if change.services:
        term.run_shown(gpu.enable_units_command(change.services, root, live))
    if mode == "integrated" and root == Path("/"):
        # Already loaded this boot (the live session installs and loads the
        # driver first): unload now, the blacklist takes over from here.
        term.run_shown(["modprobe", "-r", *gpu_fallback.NVIDIA_MODULES])
    # The live system boots an initramfs from the medium; another root is the
    # installer's job.
    if live or root != Path("/"):
        if change.needs_initramfs:
            term.show_note(_("The initramfs is not rebuilt here"))
    elif rebuild:
        if not rebuild_initramfs(change.needs_initramfs):
            return term.EXIT_FAILED
    elif change.needs_initramfs:
        _owe_initramfs_rebuild()
    for note in change.notes:
        term.show_note(note)
    term.show_done(_("GPU mode: {}").format(term.bold(change.mode)))
    return term.EXIT_OK


def _uses_pacman(args: argparse.Namespace) -> bool:
    """Live media, the installer and a chroot (--no-load) install with
    pacman; an installed system goes through Pamac."""
    return (
        bool(args.root or args.pmconfig)
        or getattr(args, "no_load", False)
        or LIVE_MARKER.exists()
    )


def _configure_as_root(load: bool = True) -> int:
    if is_root():
        return _configure(load)
    command = ["gpu", "configure"]
    if not load:
        command.append("--no-load")
    return privileged.elevate(command)


def _install_with_pamac(args: argparse.Namespace) -> int:
    """The plan's packages, and the other NVIDIA branch's out, in one Pamac
    transaction as the calling user; then the system files as root."""
    installed = pacman.installed_versions()
    kernels = gpu.installed_kernels()
    if not _nonfree(args) and gpu.installed_branch(installed):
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
        plan = _build_plan(args, installed, kernels)
    except ValueError as error:
        term.show_error(str(error))
        return term.EXIT_USAGE
    _describe_plan(plan)
    # Nothing is touched when the driver cannot be complete: a userspace
    # without a module (or the reverse) is a black screen, not a driver.
    missing = essential_missing(plan)
    if missing:
        term.show_error(
            _("NVIDIA driver packages missing from the repositories: {}").format(
                " ".join(missing)
            )
        )
        return term.EXIT_FAILED
    replaced, blocked = packages_to_replace(plan, installed, kernels)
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


def _remove() -> int:
    """The NVIDIA proprietary driver out through Pamac, as the calling user;
    the package hook clears its files inside the transaction."""
    installed = pacman.installed_versions()
    packages = nvidia_removal(installed, gpu.installed_kernels())
    if not packages:
        term.show(term.info(_("The NVIDIA proprietary driver is not installed")))
        return term.EXIT_OK
    if LIVE_MARKER.exists():
        # Live media stay on pacman, as root, like gpu install there.
        if not is_root():
            return privileged.elevate(["gpu", "remove"])
        no_target = argparse.Namespace(root=None, pmconfig=None)
        # No -s: a kernel installed as a dependency of its module package
        # would go too.
        if not _run_pacman(_pacman_remove(packages, "-Rn", no_target)):
            term.show_error(_("Removing the NVIDIA driver failed."))
            return term.EXIT_FAILED
        return _configure()
    code = pamac.run(["remove", "--no-orphans", *packages])
    if code != 0:
        pamac.report_failure(
            installed,
            _("Removing the NVIDIA driver failed (Pamac exit code {}).").format(code),
        )
        return term.EXIT_FAILED
    return term.EXIT_OK


def _configure(load: bool = True) -> int:
    """Make the system files match the installed packages: those of the
    installed NVIDIA branch, or none of NVIDIA's; then the plan's services."""
    installed = pacman.installed_versions()
    branch = gpu.installed_branch(installed)
    if branch and not gpu.nvidia_gpus(gpu.scan_pci()):
        # The driver without its card (CUDA, an external GPU unplugged): its
        # files wait for the card, untouched.
        term.show(term.info(_("No NVIDIA GPU in this computer: nothing to set up.")))
        return term.EXIT_OK
    try:
        # No package is chosen here, so the repositories are not read.
        plan = gpu.build_plan(
            gpu.scan_pci(),
            gpu.installed_kernels(),
            repo=(),
            virtualization=gpu.detect_virtualization(),
            chips=gpu.load_supported_gpus(),
            installed=installed,
            nvidia_branch=branch,
            wayland_only=gpu.no_x11_session(),
        )
    except ValueError as error:
        term.show_error(
            _("The installed NVIDIA driver cannot be set up: {}").format(error)
        )
        return term.EXIT_FAILED
    if branch:
        if not _set_up(plan, Path("/"), load):
            return term.EXIT_FAILED
        term.show_done(_("Graphics drivers ready."))
        return term.EXIT_OK
    cleaned = _clean_up_nvidia(Path("/"), installed)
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


def _clean_up_nvidia(root: Path, installed: Collection[str]) -> bool:
    """The NVIDIA driver's own files, mhwd's NVIDIA settings, the GPU mode and
    the nouveau fallback; False when the initramfs that still holds them could
    not be rebuilt."""
    files = [gpu.NVIDIA_MODULES_LOAD, gpu.NVIDIA_POWER_MODPROBE, gpu.NVIDIA_POWER_UDEV]
    for relative in gpu.remove_files(root, files):
        term.show(term.info(_("Removed {}").format(root / relative)))
    mhwd = gpu.clear_mhwd_nvidia(root, installed)
    for relative in mhwd:
        done = _("Wrote {}") if (root / relative).exists() else _("Removed {}")
        term.show(term.info(done.format(root / relative)))
    change = gpu_mode.clear_mode(root)
    for relative in change.removed:
        term.show(term.info(_("Removed {}").format(root / relative)))
    cleared = gpu_fallback.clear_persisted(root)
    in_initramfs = [r for r in cleared if r not in gpu_fallback.SAFE_VIDEO_REMEMBERED]
    for relative in cleared:
        term.show(term.info(_("Removed {}").format(root / relative)))
    if LIVE_MARKER.exists():
        return True
    return rebuild_initramfs(
        change.needs_initramfs or bool(in_initramfs) or bool(mhwd), root
    )


def _lift_persisted_fallback(root: Path) -> bool:
    """True when the initramfs still holds the block it removes from *root*."""
    cleared = gpu_fallback.clear_persisted(root)
    for relative in cleared:
        term.show(term.info(_("Removed {} (nouveau fallback)").format(root / relative)))
    # Only the module blacklist reaches the initramfs, not the safe-video memory.
    return any(r not in gpu_fallback.SAFE_VIDEO_REMEMBERED for r in cleared)


def _clear_persisted_fallback(root: Path) -> bool:
    """The NVIDIA driver was installed again: let it try at the next boot.
    False when the initramfs that still blocks it could not be rebuilt."""
    in_initramfs = _lift_persisted_fallback(root)
    if LIVE_MARKER.exists():
        return True
    return rebuild_initramfs(in_initramfs, root)


def _owe_initramfs_rebuild() -> None:
    """Marked before the work: a run stopped halfway leaves nothing else that
    tells the next one the initramfs is stale. Never in the way of that work."""
    try:
        gpu.INITRAMFS_REBUILD_OWED.parent.mkdir(parents=True, exist_ok=True)
        gpu.INITRAMFS_REBUILD_OWED.touch()
    except OSError as error:
        term.show_error(str(error))


def rebuild_initramfs(
    needed: bool, root: Path = Path("/"), failure: str | None = None
) -> bool:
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
    if not (needed or gpu.INITRAMFS_REBUILD_OWED.exists()):
        return True
    _owe_initramfs_rebuild()
    if term.run_shown(["mkinitcpio", "-P"]):
        gpu.INITRAMFS_REBUILD_OWED.unlink(missing_ok=True)
        return True
    term.show_error(failure or _("Rebuilding the initramfs failed."))
    return False


DISPLAY_TIMEOUT = 120  # seconds for a login screen or session to appear
DISPLAY_POLL = 5
# A greeter session left without its compositor longer than this is a black
# screen, not one still starting on a slow disk.
GREETER_GRACE = 45
DISPLAY_MANAGER = Path("/etc/systemd/system/display-manager.service")
SAFE_VIDEO_VERSIONS = Path("/usr/lib/big-driver-manager/safe-video-versions")


def _logind_sessions() -> list[dict[str, str]] | None:
    """Graphical-session properties of every session; None when logind could
    not be asked, which must never read as "no session"."""

    def run(*args: str) -> str | None:
        try:
            result = subprocess.run(
                ["loginctl", *args],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
        return result.stdout if result.returncode == 0 else None

    listing = run("list-sessions", "--no-legend")
    if listing is None:
        return None
    sessions = []
    for line in listing.splitlines():
        if not line.split():
            continue
        properties = run(
            "show-session",
            line.split()[0],
            "-p",
            "Type",
            "-p",
            "Class",
            "-p",
            "State",
            "-p",
            "Remote",
            "-p",
            "Name",
            "-p",
            "User",
            "-p",
            "Id",
        )
        if properties is None:
            continue  # the session ended between the two queries
        sessions.append(
            dict(item.split("=", 1) for item in properties.splitlines() if "=" in item)
        )
    return sessions


PROC = Path("/proc")


def _drm_holders() -> dict[str, set[int]]:
    """The processes of each account, root aside, holding a DRM card open:
    the compositors, which take the card from logind."""
    holders: dict[str, set[int]] = {}
    for process in PROC.iterdir():
        if not process.name.isdigit():
            continue
        try:
            # The real uid: /proc/PID itself is root's for a non-dumpable process.
            # Bytes: a process names itself, in any encoding.
            status = (process / "status").read_bytes()
            uid = int(status.split(b"\nUid:", 1)[1].split()[0])
            if uid == 0:
                continue
            for fd in (process / "fd").iterdir():
                if os.readlink(fd).startswith("/dev/dri/card"):
                    holders.setdefault(str(uid), set()).add(int(process.name))
                    break
        except OSError:
            continue  # the process ended while being read
    return holders


def _wait_for_display() -> str | None:
    """None once a login screen or session draws, or when logind cannot be
    asked; otherwise why the screen stayed black."""
    deadline = time.monotonic() + DISPLAY_TIMEOUT
    without_compositor_since = None
    previous: dict[str, set[int]] = {}
    seen: set[str] = set()
    while time.monotonic() < deadline:
        sessions = _logind_sessions()
        holders = _drm_holders()
        # The same session and compositor on two polls in a row: one crashing
        # and started again by its display manager is no login screen.
        steady = {
            uid for uid, pids in holders.items() if pids & previous.get(uid, set())
        }
        previous = holders
        lasting = [s for s in sessions or () if s.get("Id", "") in seen]
        seen = {s.get("Id", "") for s in sessions or ()}
        greeters = [s for s in sessions or () if s.get("Class") == "greeter"]
        if sessions is None:
            without_compositor_since = None
        elif gpu_fallback.visible_session(lasting, steady.__contains__):
            return None
        elif gpu_fallback.visible_session(greeters):
            # The greeter's session is there but its compositor is not.
            now = time.monotonic()
            without_compositor_since = without_compositor_since or now
            if now - without_compositor_since >= GREETER_GRACE:
                return "the login screen's compositor stopped"
        else:
            without_compositor_since = None
        time.sleep(DISPLAY_POLL)
    if _logind_sessions() is None:
        return None  # nothing known: never act on a failed query
    return f"no login screen or session appeared within {DISPLAY_TIMEOUT} s"


def _display_check() -> int:
    """After the display manager starts: when no login screen nor session
    shows up, treat it as the black screen it is."""
    cause = _wait_for_display()
    return term.EXIT_OK if cause is None else _display_failed(cause)


def _restart_display_manager() -> None:
    term.run_shown(["systemctl", "reset-failed", "display-manager.service"])
    term.run_shown(["systemctl", "restart", "--no-block", "display-manager.service"])


# A display manager failing later than this is not a boot that never showed
# a screen: the session was up, leave the driver alone.
DISPLAY_FAILURE_WINDOW = 600  # seconds of uptime
LOCK = Path("/run/big-driver-manager/display.lock")


def _uptime() -> float:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _display_failed(cause: str = "the display manager failed") -> int:
    """The display did not come up, once per boot: where the display manager
    reads the software settings, start its login screen again drawn in
    software, the same for every GPU, with the driver left installed and
    loaded (NVIDIA's console keeps its modules in use); elsewhere the NVIDIA
    driver is blamed and nouveau takes the card."""
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    # display-check and display-failed may both fire: one at a time.
    with LOCK.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _display_failed_locked(cause)


# Display managers whose login screen reads the software settings: Plasma
# Login and GDM through their accounts' user managers, SDDM through
# GreeterEnvironment, greetd through the login shell it starts the greeter in.
SAFE_VIDEO_DISPLAY_MANAGERS = frozenset(
    {"plasmalogin.service", "gdm.service", "sddm.service", "greetd.service"}
)


def _display_failed_locked(cause: str) -> int:
    if _uptime() > DISPLAY_FAILURE_WINDOW:
        term.show_note(
            _(
                "The display manager failed long after boot, not while the driver started"
            )
        )
        return term.EXIT_OK
    # Decided before the lock, or by a unit's failure: a login screen or a
    # session may be up by now, and restarting would end that session.
    sessions = _logind_sessions()
    if sessions is None or gpu_fallback.visible_session(
        sessions, _drm_holders().__contains__
    ):
        return term.EXIT_OK
    if DISPLAY_MANAGER.resolve().name in SAFE_VIDEO_DISPLAY_MANAGERS:
        if _nouveau_first(cause):
            return term.EXIT_OK
        return _safe_video(cause)
    # Other display managers do not read the software settings: there the
    # NVIDIA driver alone is blamed, and nouveau takes over once per boot.
    if gpu_fallback.recorded() or not gpu_fallback.nvidia_in_use(gpu.scan_pci()):
        return term.EXIT_OK
    return _nouveau_fallback(cause)


def _nouveau_first(cause: str) -> bool:
    """An NVIDIA driver without Wayland support (470xx) where no X11 session
    is installed starts no login screen, in software or not: nouveau gets the
    card first, once per boot. True once it drives it and the login screen
    starts again; otherwise the NVIDIA driver is loaded back and the caller
    goes on as for any other driver."""
    if gpu_fallback.recorded() or not gpu_fallback.nvidia_in_use(gpu.scan_pci()):
        return False
    try:
        branch = gpu.installed_branch(pacman.installed_versions())
    except CommandError as error:
        term.show_error(str(error))
        return False
    if not branch or gpu.BRANCHES[branch].wayland or not gpu.no_x11_session():
        return False
    reason = f"{cause} with the NVIDIA driver"
    if not _fall_back(reason):
        return False
    devices = gpu.scan_pci()
    if not gpu_fallback.nouveau_drives(devices):
        _load_nvidia_back()
        return False
    _restart_without_nvidia(reason, devices)
    return True


def _hide_unused_nvidia_vulkan(devices: list[gpu.PciDevice]) -> None:
    """Never fatal: the display manager starts without the setting too."""
    try:
        gpu_fallback.hide_unused_nvidia_vulkan(devices)
    except OSError as error:
        term.show_error(str(error))


def _load_nvidia_back() -> None:
    """After _fall_back left the card without a driver: no block stays, which
    would refuse this modprobe and leave the later boots without one too."""
    term.show_error(_("nouveau did not take the NVIDIA GPU."))
    if (Path("/") / gpu_fallback.PERSIST_MODPROBE).exists():
        _owe_initramfs_rebuild()
    try:
        _lift_persisted_fallback(Path("/"))
    except OSError as error:
        term.show_error(str(error))
    term.run_shown(["modprobe", "-r", "nouveau"])
    term.run_shown(["modprobe", "nvidia_drm"])
    _settle()


def _persist_nouveau(reason: str) -> bool:
    """The next boots keep NVIDIA out; False when that could not be written."""
    try:
        written = gpu_fallback.persist(Path("/"), reason)
    except OSError as error:
        term.show_error(str(error))
        return False
    for relative in written:
        term.show(term.info(_("Wrote {}").format(f"/{relative}")))
    return True


def _restart_without_nvidia(reason: str, devices: list[gpu.PciDevice]) -> None:
    """After _fall_back, with *devices* as it left them: the login screen
    starts again, and outside live media the next boots keep NVIDIA out."""
    persisted = not LIVE_MARKER.exists() and _persist_nouveau(reason)
    _hide_unused_nvidia_vulkan(devices)
    _restart_display_manager()
    if persisted:
        rebuild_initramfs(
            True,
            failure=_(
                "Rebuilding the initramfs failed; the next boot may load NVIDIA again."
            ),
        )


def _safe_video(cause: str) -> int:
    """Start the login screen again with Mesa drawing in software, once per boot."""
    if gpu_fallback.SAFE_VIDEO.exists():
        term.show_error(
            _(
                "The login screen did not come up in software rendering either; "
                "not restarting it again."
            )
        )
        # Remembered before it was known to work: the next boots try the
        # hardware driver again instead of software that fails too.
        gpu_fallback.forget_safe_video(Path("/"))
        return term.EXIT_FAILED
    sddm = None
    if DISPLAY_MANAGER.resolve().name == "sddm.service":
        sddm = gpu_fallback.sddm_greeter_config()
        if sddm is None:
            term.show_error(
                _(
                    "A file SDDM reads after the software settings sets GreeterEnvironment; "
                    "SDDM's login screen keeps the hardware driver."
                )
            )
            return term.EXIT_FAILED
    gpu_fallback.enable_safe_video(cause, sddm=sddm)
    # The next boots with these same kernel, Mesa and NVIDIA versions start in
    # software straight away; an update of any of them tries the driver again.
    # Not from live media, whose state the installed system could inherit.
    if not LIVE_MARKER.exists():
        term.run_shown([str(SAFE_VIDEO_VERSIONS), "remember"])
    term.show(term.step(_("Restarting the login screen with software rendering")))
    _restart_display_manager()
    return term.EXIT_OK


def _nouveau_fallback(cause: str) -> int:
    persisted_before = gpu_fallback.persisted_reason(Path("/"))
    reason = f"{cause} with the NVIDIA driver"
    if not _fall_back(reason):
        return term.EXIT_FAILED
    devices = gpu.scan_pci()
    if not gpu_fallback.nvidia_in_use(devices):
        if gpu_fallback.nouveau_drives(devices) or gpu_fallback.has_screen(devices):
            _restart_without_nvidia(reason, devices)
            return term.EXIT_OK
        _load_nvidia_back()
        return term.EXIT_FAILED
    if LIVE_MARKER.exists():
        term.show_error(
            _(
                "The NVIDIA modules could not be unloaded; restart and choose "
                "the boot entry without proprietary drivers."
            )
        )
        return term.EXIT_FAILED
    if not _persist_nouveau(reason):
        return term.EXIT_FAILED
    failure = _("Rebuilding the initramfs failed; not restarting into the same state.")
    if persisted_before:
        failure = _(
            "NVIDIA still loads although the fallback blocks it; not restarting "
            "again. Rebuild the initramfs (mkinitcpio -P) or remove the NVIDIA "
            "driver from a text console."
        )
        # This boot already ran under the fallback and NVIDIA still came up.
        # Unless an owed rebuild explains it, restarting again would loop.
        if not gpu.INITRAMFS_REBUILD_OWED.exists():
            term.show_error(failure)
            return term.EXIT_FAILED
    if not rebuild_initramfs(True, failure=failure):
        return term.EXIT_FAILED
    term.show(term.step(_("Restarting once to start with nouveau")))
    term.run_shown(["systemctl", "reboot"])
    return term.EXIT_OK


def requested_mode(cmdline: list[str]) -> str | None:
    """GPU mode asked for on the kernel command line of a live boot.

    ``bdm.gpu=hybrid|nvidia|integrated``; the older ``bignvidia=`` of the
    BigLinux live menu is understood too (1-8 integrated primary, 9-16 NVIDIA).
    """
    value = _cmdline_value("bdm.gpu", cmdline) or _cmdline_value("bignvidia", cmdline)
    if value in gpu_mode.MODES:
        return value
    if value and value.isdigit() and 1 <= int(value) <= 16:
        return "nvidia" if int(value) >= 9 else "hybrid"
    return None


def _boot() -> int:
    """Before the display manager and user managers: keep hybrid machines
    in their mode."""
    live = LIVE_MARKER.exists()
    devices = gpu.scan_pci()
    # The proprietary driver is installed and allowed: it must have taken the
    # card by now (modules-load.d, udev), or the display manager would start
    # on a card nobody drives. Every login waits for this unit, so pacman is
    # asked only about an NVIDIA card left without a driver.
    integrated = gpu_mode.read_mode() == "integrated"
    status, unread = term.EXIT_OK, None
    if not integrated and gpu_fallback.undriven_nvidia(devices):
        try:
            branch = gpu.installed_branch(pacman.installed_versions())
        except CommandError as error:
            branch, unread = None, error
        if branch:
            _verify_nvidia(branch)
            devices = gpu.scan_pci()
    if gpu_mode.is_hybrid(devices):
        requested = requested_mode(cmdline_args())
        if requested and live:
            status = _apply_mode(requested, Path("/"), live)
        elif gpu_mode.read_mode() is None:
            # The unit's time limit would stop mkinitcpio halfway.
            status = _apply_mode("hybrid", Path("/"), live, rebuild=False)
        # The mode may have unloaded the NVIDIA driver.
        devices = gpu.scan_pci()
    _hide_unused_nvidia_vulkan(devices)
    if unread:
        # Whether the NVIDIA driver should have the card stays unknown: the
        # failed unit says so instead of passing for a computer without it.
        term.show_error(str(unread))
        return term.EXIT_FAILED
    return status


def kernel_packages_missing(plan: gpu.GpuPlan, installed: Collection[str]) -> list[str]:
    """Driver packages a kernel of the plan still lacks (module, DKMS,
    headers), those the repositories lack too included. A card that runs the
    open module takes either flavor of the branch's; an older one only the
    proprietary."""
    branch = gpu.BRANCHES[plan.nvidia.branch]
    modules, dkms = {branch.module}, {branch.dkms}
    if plan.nvidia.open_capable and branch.open_module:
        modules.add(branch.open_module)
        dkms.add(branch.open_dkms)
    has_dkms = any(name in installed for name in dkms)
    lacking = [
        kernel
        for kernel in plan.kernels
        if not any(f"{kernel}-{module}" in installed for module in modules)
        and not (has_dkms and f"{kernel}-headers" in installed)
    ]
    names = {f"{kernel}-{part}" for kernel in lacking for part in (*modules, "headers")}
    # The plan wants the headers of the kernels DKMS builds the module for.
    built = any(f"{kernel}-headers" in plan.wanted for kernel in lacking)
    if built and not has_dkms:
        names |= dkms
    return [name for name in plan.wanted if name in names and name not in installed]


def _enable_modeset() -> int:
    """Comment out the administrator's modprobe.d lines that turn NVIDIA
    modesetting off, and rebuild the initramfs that copies them, or finish a
    rebuild an earlier run left owed; a kernel argument or a package's file
    is only named."""
    sources = gpu_fallback.modeset_off_sources(cmdline_args())
    for source in sources:
        if source.path is None:
            term.show_error(
                _(
                    "The kernel command line turns NVIDIA mode setting off ({}): "
                    "remove it in the boot loader's settings."
                ).format(source.text)
            )
        elif not gpu_fallback.editable(source):
            term.show_error(
                _(
                    "{path} turns NVIDIA mode setting off on line {line}; it belongs "
                    "to a package, so it is left as it is."
                ).format(path=source.path, line=source.line)
            )
    editable = [s for s in sources if gpu_fallback.editable(s)]
    if not editable and not gpu.INITRAMFS_REBUILD_OWED.exists():
        term.show_error(_("No administrator setting turns NVIDIA mode setting off."))
        return term.EXIT_FAILED
    if editable:
        # Not edited without the mark: no line would be left to find after a
        # run stopped halfway.
        gpu.INITRAMFS_REBUILD_OWED.parent.mkdir(parents=True, exist_ok=True)
        gpu.INITRAMFS_REBUILD_OWED.touch()
    try:
        copies = gpu_fallback.turn_modeset_on(editable)
    except (OSError, ValueError) as error:
        term.show_error(str(error))
        return term.EXIT_FAILED
    for source in editable:
        term.show(
            term.info(
                _("Commented out line {line} of {path}").format(
                    line=source.line, path=source.path
                )
            )
        )
    for copy in copies:
        term.show(term.info(_("Kept the previous file as {}").format(copy)))
    if not rebuild_initramfs(bool(editable)):
        return term.EXIT_FAILED
    if len(editable) < len(sources):
        return term.EXIT_FAILED
    term.show_done(_("NVIDIA mode setting turns on at the next boot."))
    return term.EXIT_OK


def _check() -> int:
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
    branch = gpu.installed_branch(installed)
    cards = gpu.nvidia_gpus(gpu.scan_pci())
    if not branch or not cards:
        return term.EXIT_OK
    chips = gpu.load_supported_gpus()
    supported = [d for d in cards if _supports(branch, d, chips)] or cards
    try:
        plan = gpu.build_plan(
            supported,
            gpu.installed_kernels(),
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
    missing = kernel_packages_missing(plan, installed)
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


def N_(text: str) -> str:
    return text


# gpu_fallback.video_problem's answers, as the person reads them.
PROBLEM_TEXT = {
    "nvidia-module-missing": (
        N_("NVIDIA driver did not start"),
        N_(
            "The running kernel has no NVIDIA driver module, so the NVIDIA card "
            "works without its driver. Repair the driver to install it."
        ),
    ),
    "nvidia-version-mismatch": (
        N_("NVIDIA driver did not start"),
        N_(
            "The NVIDIA driver module and its libraries are different versions, "
            "which an interrupted update leaves behind. Repair the driver to "
            "install matching ones."
        ),
    ),
    "nvidia-firmware-missing": (
        N_("NVIDIA driver did not start"),
        N_(
            "Files of the NVIDIA driver's GPU firmware are missing, which a broken "
            "update leaves behind. Repair the driver to install them again."
        ),
    ),
    "nvidia-modeset-off": (
        N_("NVIDIA driver without display control"),
        N_(
            "A setting turns the NVIDIA driver's mode setting off, so the screen "
            "is drawn without acceleration, at the resolution the computer starts "
            "with. Repairing undoes that setting."
        ),
    ),
    "nvidia-failed": (
        N_("NVIDIA driver did not start"),
        N_(
            "The NVIDIA driver did not start on this boot. Repairing installs the "
            "driver this card needs again; a restart shows whether it starts."
        ),
    ),
    "safe-video": (
        N_("Video in safe mode"),
        N_(
            "The video driver did not start, so the screen is drawn without "
            "acceleration and may be slow. Use the Driver Manager to fix it."
        ),
    ),
    "no-driver": (
        N_("No video driver"),
        N_(
            "No video driver is loaded: the screen uses the computer's basic "
            "video, with a fixed resolution and no acceleration. Use the Driver "
            "Manager to install one."
        ),
    ),
}


def problem_text(problem: str) -> tuple[str, str]:
    """Title and explanation of a gpu_fallback.video_problem answer."""
    title, body = PROBLEM_TEXT[problem]
    return _(title), _(body)


_MODE_TEXT = {
    "hybrid": N_("the integrated GPU draws the screen, NVIDIA on demand (prime-run)"),
    "nvidia": N_("NVIDIA draws the screen (Xorg sessions)"),
    "integrated": N_("NVIDIA turned off"),
}


def _detect_info() -> dict:
    devices = gpu.display_devices(gpu.scan_pci())
    return {
        "gpus": [{**d.__dict__, "vendor_name": d.vendor_name} for d in devices],
        "hybrid": gpu_mode.is_hybrid(devices),
        "kernels": gpu.installed_kernels(),
        "virtualization": gpu.detect_virtualization(),
    }


def _show_detect(info: dict) -> None:
    term.show(term.heading(_("Graphics")))
    term.show(
        term.table(_gpu_rows(info["gpus"]))
        or "  " + term.dim(_("no display controller"))
    )
    term.show("")
    term.show(term.label(_("Hybrid"), _yes_no(info["hybrid"])))
    term.show(term.label(_("Kernels"), ", ".join(info["kernels"]) or _("none")))
    if info["virtualization"]:
        term.show(term.label(_("Virtual machine"), info["virtualization"]))


def _status_info(installed: Collection[str]) -> dict:
    devices = gpu.scan_pci()
    return {
        "mode": gpu_mode.read_mode(),
        "nvidia_fallback": gpu_fallback.recorded(),
        "nvidia_fallback_persisted": gpu_fallback.persisted_reason(Path("/")),
        "nvidia_in_use": gpu_fallback.nvidia_in_use(devices),
        "hybrid": gpu_mode.is_hybrid(devices),
        "nvidia": bool(gpu.nvidia_gpus(devices)),
        "nvidia_driver": gpu.installed_branch(installed),
    }


def _show_status(info: dict) -> None:
    term.show(term.heading(_("GPU status")))
    mode = info["mode"]
    if mode in _MODE_TEXT:
        shown = term.style(mode, "bold", "cyan") + term.dim(" - " + _(_MODE_TEXT[mode]))
    else:
        shown = term.dim(_("not set"))
    term.show(term.label(_("Mode"), shown))
    term.show(term.label(_("Hybrid"), _yes_no(info["hybrid"])))
    term.show(term.label(_("NVIDIA GPU"), _yes_no(info["nvidia"])))
    branch = info["nvidia_driver"]
    term.show(
        term.label(
            _("NVIDIA driver"),
            term.style(branch, "bold", "green")
            if branch
            else term.dim(_("not installed")),
        )
    )
    # A record outlives its fallback: the NVIDIA driver may drive the card again.
    for reason in (info["nvidia_fallback"], info["nvidia_fallback_persisted"]):
        if reason and not info["nvidia_in_use"]:
            term.show_note(
                _("Using nouveau instead of the NVIDIA driver: {}").format(reason)
            )
            break


def run(args: argparse.Namespace) -> int:
    action = args.gpu_action or "detect"
    if action == "detect":
        info = _detect_info()
        if getattr(args, "json", False):
            term.show(json.dumps(info, indent=2))
        else:
            _show_detect(info)
        return term.EXIT_OK
    if action == "status":
        info = _status_info(pacman.installed_versions())
        if args.json:
            term.show(json.dumps(info))
        else:
            _show_status(info)
        return term.EXIT_OK

    if action == "check":
        return _check()
    if action == "problem":
        # One line each, for the login notice: the answer, title, explanation.
        problem = gpu_fallback.video_problem(gpu.scan_pci(), cmdline=cmdline_args())
        if problem:
            term.show("\n".join((problem, *problem_text(problem))))
        return term.EXIT_OK
    if action in ("display-check", "display-failed") and not is_root():
        term.show_error(_("This needs administrator rights."))
        return term.EXIT_NOT_ROOT
    if action == "display-check":
        return _display_check()
    if action == "enable-modeset":
        if not is_root():
            term.show_error(_("This needs administrator rights."))
            return term.EXIT_NOT_ROOT
        return _enable_modeset()
    if action == "display-failed":
        return _display_failed()

    refusal = _refuse_redirection(args)
    if refusal:
        term.show_error(refusal)
        return term.EXIT_USAGE
    if action == "plan":
        installed = pacman.installed_versions(_pacman_root(args))
        kernels = gpu.installed_kernels(_target_root(args))
        try:
            plan = _build_plan(args, installed, kernels)
        except ValueError as error:
            term.show_error(str(error))
            return term.EXIT_USAGE
        if args.json:
            replace, blocked = packages_to_replace(
                plan, installed, kernels, _pacman_root(args)
            )
            info = {
                **plan.to_dict(),
                "replace": replace,
                # What else removing them breaks.
                "blocked": sorted(blocked),
                "missing": essential_missing(plan),
            }
            term.show(json.dumps(info, indent=2))
        else:
            _describe_plan(plan)
        return term.EXIT_OK
    if action == "install" and not _uses_pacman(args):
        return _install_with_pamac(args)
    if action == "remove":
        return _remove()

    if not is_root():
        if action == "boot":
            term.show_error(_("This needs administrator rights."))
            return term.EXIT_NOT_ROOT
        return privileged.elevate(getattr(args, "argv", None) or ["gpu", action])
    if action == "install":
        return _install(args)
    if action == "configure":
        if args.no_load and os.environ.get(SETUP_FOLLOWS):
            return term.EXIT_OK
        if args.no_load and gpu.in_chroot() and not HOST_LIVE_MARKER.exists():
            # The package hook in an image build: the build host's cards are
            # not the ones the target system will run on. A chroot opened from
            # live media (the installer's mhwd job) runs on the target machine.
            term.show(
                term.info(_("Inside a chroot: the graphics settings stay as they are."))
            )
            return term.EXIT_OK
        return _configure(load=not args.no_load)
    if action == "mode":
        return _apply_mode(args.mode, _target_root(args), LIVE_MARKER.exists())
    if action == "boot":
        return _boot()
    return term.EXIT_USAGE
