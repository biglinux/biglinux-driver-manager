"""Graphics driver selection, without mhwd.

Three questions decide what a machine needs:

* Which display controllers it has -- read from sysfs (PCI class 0x03xx),
  matched by vendor ID, never by the vendor names lspci prints.
* Which NVIDIA driver each NVIDIA chip takes -- from NVIDIA's own
  supported-gpus.json (shipped by nvidia-driver-assistant): the legacy branch
  a chip belongs to, whether it runs the open kernel module, whether it
  supports runtime power management.
* Which kernels are installed -- from the ``pkgbase`` file every kernel package
  puts in /usr/lib/modules/<version>/, so linux-big, linuxNN-comm and any other
  kernel get their module package (``<pkgbase>-nvidia-open``...) with no list
  of kernel names to keep up to date.

``build_plan`` combines the three into the packages, services and
configuration files to install; ``gpu_cli`` carries it out as root.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core.i18n import _
from core.kernel_manager import scan_module_kernels
from core.logging_config import get_logger
from core.subprocess_env import subprocess_env

_logger = get_logger("Gpu")

VENDOR_NVIDIA = "10de"
VENDOR_INTEL = "8086"
VENDOR_AMD = "1002"
_VENDOR_NAMES = {VENDOR_NVIDIA: "nvidia", VENDOR_INTEL: "intel", VENDOR_AMD: "amd"}
# Virtual GPUs: QEMU/virtio, Red Hat QXL, VirtualBox, VMware, Cirrus
_VIRTUAL_VENDORS = frozenset({"1af4", "1b36", "80ee", "15ad", "1013"})

# Test overrides (fake sysfs, NVIDIA table) only with BDM_TEST=1: they change
# what gets installed as root, so they are not read by accident.
_TESTING = os.environ.get("BDM_TEST") == "1"
SUPPORTED_GPUS_JSON = Path(
    (_TESTING and os.environ.get("BDM_SUPPORTED_GPUS"))
    or "/usr/share/nvidia-driver-assistant/supported-gpus/supported-gpus.json"
)
BROADCOM_WL_IDS = (
    Path(__file__).resolve().parent.parent
    / "assets"
    / "device-ids"
    / "broadcom-wl"
    / "pci.ids"
)

# Open drivers that claim the Broadcom cards wl drives.
BROADCOM_OPEN_MODULES = (
    "b43",
    "b43legacy",
    "ssb",
    "bcm43xx",
    "brcm80211",
    "brcmfmac",
    "brcmsmac",
    "bcma",
)

# Files this module owns on the target system.
NVIDIA_MODULES_LOAD = "etc/modules-load.d/big-driver-manager-nvidia.conf"
NVIDIA_POWER_MODPROBE = "etc/modprobe.d/big-driver-manager-nvidia-power.conf"
NVIDIA_POWER_UDEV = "etc/udev/rules.d/80-big-driver-manager-nvidia-power.rules"
# What mhwd's NVIDIA profiles (video-nvidia*, video-hybrid-*-nvidia-*) and
# mhwd-gpu --setmod nvidia write besides their packages. Their post_remove
# undoes it, which a pacman removal of the packages never runs; left behind,
# mhwd-gpu.conf keeps nouveau and drm blacklisted and no driver takes the card.
MHWD_PROFILES = "var/lib/mhwd/local/pci"
MHWD_NVIDIA_FILES = (
    "etc/X11/mhwd.d/nvidia.conf",
    "etc/udev/rules.d/90-mhwd-prime-powermanagement.rules",
)
MHWD_XORG_LINK = "etc/X11/xorg.conf.d/90-mhwd.conf"
MHWD_NVIDIA_LINES = {
    "etc/modprobe.d/mhwd-gpu.conf": (
        "blacklist nouveau",
        "blacklist ttm",
        "blacklist drm_kms_helper",
        "blacklist drm",
        "options nvidia",
    ),
    "etc/modules-load.d/mhwd-gpu.conf": ("nvidia",),
}
_NVIDIA_USERSPACE = re.compile(r"nvidia(-\d+xx)?-utils")
# An initramfs rebuild that failed or was cut short after its files changed:
# kept until one succeeds, since nothing in the files tells that one is owed.
INITRAMFS_REBUILD_OWED = Path("/var/lib/big-driver-manager/initramfs-rebuild-owed")

# NVIDIA README, "PCI-Express Runtime D3 (RTD3) Power Management": let the
# dGPU sleep when idle, and drop the USB/UCSI functions some cards expose,
# which would otherwise keep it awake.
NVIDIA_POWER_UDEV_RULES = """\
# Managed by big-driver-manager-cli. Do not edit.
# Remove NVIDIA USB xHCI Host Controller and USB Type-C UCSI functions, if present
ACTION=="add", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x0c0330", ATTR{remove}="1"
ACTION=="add", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x0c8000", ATTR{remove}="1"
# Enable runtime PM for NVIDIA VGA/3D controllers on driver bind, disable on unbind
ACTION=="bind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030000", TEST=="power/control", ATTR{power/control}="auto"
ACTION=="bind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030200", TEST=="power/control", ATTR{power/control}="auto"
ACTION=="unbind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030000", TEST=="power/control", ATTR{power/control}="on"
ACTION=="unbind", SUBSYSTEM=="pci", ATTR{vendor}=="0x10de", ATTR{class}=="0x030200", TEST=="power/control", ATTR{power/control}="on"
"""
NVIDIA_POWER_MODPROBE_TEXT = (
    "# Managed by big-driver-manager-cli. Do not edit.\n"
    'options nvidia "NVreg_DynamicPowerManagement=0x02"\n'
)
# Load nvidia_drm early, so the compositor or Xorg finds it on first start.
NVIDIA_MODULES_LOAD_TEXT = (
    "# Managed by big-driver-manager-cli. Do not edit.\nnvidia_drm\n"
)


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class PciDevice:
    slot: str
    vendor: str  # lowercase hex, no 0x
    device: str
    pci_class: int
    boot_vga: bool = False
    driver: str | None = None

    @property
    def is_display(self) -> bool:
        return self.pci_class >> 16 == 0x03

    @property
    def vendor_name(self) -> str:
        if self.vendor in _VENDOR_NAMES:
            return _VENDOR_NAMES[self.vendor]
        return "virtual" if self.vendor in _VIRTUAL_VENDORS else "other"


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _hex(value: str) -> str:
    return value.lower().removeprefix("0x")


SYS_ROOT = Path((_TESTING and os.environ.get("BDM_SYS_ROOT")) or "/sys")


def scan_pci(sys_root: Path | None = None) -> list[PciDevice]:
    sys_root = sys_root or SYS_ROOT
    devices = []
    base = sys_root / "bus" / "pci" / "devices"
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return devices
    for entry in entries:
        try:
            pci_class = int(_read(entry / "class") or "0", 16)
        except ValueError:
            continue
        driver_link = entry / "driver"
        driver = (
            os.path.basename(os.readlink(driver_link))
            if driver_link.is_symlink()
            else None
        )
        devices.append(
            PciDevice(
                slot=entry.name,
                vendor=_hex(_read(entry / "vendor")),
                device=_hex(_read(entry / "device")),
                pci_class=pci_class,
                boot_vga=_read(entry / "boot_vga") == "1",
                driver=driver,
            )
        )
    return devices


def display_devices(devices: list[PciDevice]) -> list[PciDevice]:
    return [d for d in devices if d.is_display]


def nvidia_gpus(devices: list[PciDevice]) -> list[PciDevice]:
    return [d for d in display_devices(devices) if d.vendor == VENDOR_NVIDIA]


def detect_virtualization() -> str | None:
    """systemd-detect-virt's answer for a VM ("oracle", "vmware", "kvm"...)."""
    try:
        result = subprocess.run(
            ["systemd-detect-virt", "--vm"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    answer = result.stdout.strip()
    return answer if result.returncode == 0 and answer and answer != "none" else None


def in_chroot() -> bool:
    """True inside a chroot (an image build, a rescue or installer chroot),
    where /sys and /proc describe the host, not the system being changed."""
    try:
        result = subprocess.run(
            ["systemd-detect-virt", "--chroot"],
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        # Unknown is taken as the running system, the hook's usual target.
        return False
    return result.returncode == 0


def installed_kernels(root: Path = Path("/")) -> list[str]:
    """pkgbase of every installed kernel package, e.g. ["linux-big", "linux618"]."""
    names = []
    for kernel in scan_module_kernels(root / "usr" / "lib" / "modules"):
        if kernel["pkgbase"] and kernel["pkgbase"] not in names:
            names.append(kernel["pkgbase"])
    return names


def no_x11_session(root: Path = Path("/")) -> bool:
    """The installed desktops offer Wayland sessions only (Plasma 6.8 and
    GNOME 50 dropped their X11 ones): a driver without Wayland support leaves
    no session to start."""

    def sessions(kind: str) -> bool:
        # The display managers' default data directories; a dangling link
        # starts nothing.
        return any(
            entry.is_file()
            for share in ("usr/local/share", "usr/share")
            for entry in (root / share / kind).glob("*.desktop")
        )

    return sessions("wayland-sessions") and not sessions("xsessions")


# --------------------------------------------------------------------------
# NVIDIA driver choice
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class NvidiaChip:
    devid: str
    name: str
    legacy_branch: str | None
    features: frozenset[str]


@dataclass(frozen=True)
class DriverBranch:
    name: str
    utils: tuple[str, ...]
    lib32: tuple[str, ...]
    module: str
    open_module: str | None
    dkms: str
    open_dkms: str | None
    wayland: bool


# Oldest last: when chips disagree, the oldest branch any of them needs wins,
# because a newer driver dropped those chips while the older one still drives
# the newer chips.
BRANCHES: dict[str, DriverBranch] = {
    "current": DriverBranch(
        "current",
        ("nvidia-utils", "nvidia-settings"),
        ("lib32-nvidia-utils",),
        "nvidia",
        "nvidia-open",
        "nvidia-dkms",
        "nvidia-open-dkms",
        True,
    ),
    "580xx": DriverBranch(
        "580xx",
        ("nvidia-580xx-utils", "nvidia-580xx-settings"),
        ("lib32-nvidia-580xx-utils",),
        "nvidia-580xx",
        "nvidia-580xx-open",
        "nvidia-580xx-dkms",
        "nvidia-580xx-open-dkms",
        True,
    ),
    "470xx": DriverBranch(
        "470xx",
        ("nvidia-470xx-utils", "nvidia-470xx-settings"),
        ("lib32-nvidia-470xx-utils",),
        "nvidia-470xx",
        None,
        "nvidia-470xx-dkms",
        None,
        # 470 has no GBM: GNOME and Plasma fall back to their X11 session.
        False,
    ),
}
_BRANCH_ORDER = list(BRANCHES)


def load_supported_gpus(path: Path = SUPPORTED_GPUS_JSON) -> dict[str, NvidiaChip]:
    """Chips by device ID (lowercase, no 0x) from NVIDIA's supported-gpus.json."""
    try:
        chips = json.loads(path.read_text(encoding="utf-8"))["chips"]
    except (OSError, ValueError, KeyError) as error:
        _logger.warning("Cannot read %s: %s", path, error)
        return {}
    table: dict[str, NvidiaChip] = {}
    for chip in chips:
        devid = _hex(chip.get("devid", ""))
        if not devid or devid in table:
            continue
        table[devid] = NvidiaChip(
            devid=devid,
            name=chip.get("name", ""),
            legacy_branch=chip.get("legacybranch") or None,
            features=frozenset(f.lower() for f in chip.get("features", [])),
        )
    return table


@dataclass
class NvidiaChoice:
    branch: str | None  # key of BRANCHES; None when no chip has a usable driver
    open_module: bool = False
    runtime_pm: bool = False
    chips: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    # Every chip runs the open module (when the branch has one).
    open_capable: bool = False
    # Branches that drive every chip, newest first.
    compatible: list[str] = field(default_factory=list)
    # The branch that drives every chip but no session of the desktop: nouveau
    # takes the card, and an installed copy of the branch is removed.
    declined: str | None = None


# Besides its own branch, a chip of the current driver still runs on 580xx,
# the last branch with Maxwell, Pascal and Volta.
_ALSO_COMPATIBLE = {"current": ("580xx",), "580xx": (), "470xx": ()}


def _chip_branch(chip: NvidiaChip | None) -> tuple[str | None, bool, bool]:
    """(branch, open module, runtime PM) for one chip."""
    if chip is None:
        # Newer than the table: NVIDIA's rule is the current open driver.
        return "current", True, True
    runtime_pm = "runtimepm" in chip.features
    if not chip.legacy_branch:
        return "current", "kernelopen" in chip.features, runtime_pm
    major = chip.legacy_branch.split(".")[0]
    if major == "580":
        return "580xx", "kernelopen" in chip.features, runtime_pm
    if major == "470":
        return "470xx", False, runtime_pm
    return None, False, False


def choose_nvidia(
    devices: list[PciDevice], chips: dict[str, NvidiaChip]
) -> NvidiaChoice:
    choice = NvidiaChoice(branch=None)
    branches, open_flags, pm_flags = [], [], []
    for device in devices:
        if device.vendor != VENDOR_NVIDIA or not device.is_display:
            continue
        if not chips:
            # Without NVIDIA's table every chip would look "newer than the
            # table" and get the current open driver, which Maxwell, Pascal
            # and Kepler do not run. Choose nothing rather than guess.
            choice.unsupported.append(
                f"NVIDIA [10de:{device.device}] (supported-gpus.json missing)"
            )
            continue
        chip = chips.get(device.device)
        label = f"{chip.name if chip else 'NVIDIA'} [10de:{device.device}]"
        branch, open_module, runtime_pm = _chip_branch(chip)
        if branch is None:
            choice.unsupported.append(label)
            continue
        choice.chips.append(label)
        branches.append(branch)
        open_flags.append(open_module)
        pm_flags.append(runtime_pm)
    if branches:
        # The branches that drive every chip; the newest of them is chosen.
        # Chips no single branch drives (an Ada next to a Kepler) get none.
        per_chip = [{b, *_ALSO_COMPATIBLE[b]} for b in branches]
        common = set.intersection(*per_chip)
        choice.compatible = [b for b in _BRANCH_ORDER if b in common]
        if not choice.compatible:
            choice.unsupported += choice.chips
            choice.chips = []
            return choice
        choice.branch = choice.compatible[0]
        choice.open_capable = all(open_flags)
        has_open = BRANCHES[choice.branch].open_module is not None
        choice.open_module = has_open and choice.open_capable
        choice.runtime_pm = all(pm_flags)
    return choice


def force_branch(choice: NvidiaChoice, branch: str) -> None:
    """Use ``branch`` instead of the recommended one (the user chose it)."""
    if branch not in choice.compatible:
        raise ValueError(
            _(
                "NVIDIA {branch} does not drive this GPU (compatible: {compatible})"
            ).format(
                branch=branch, compatible=", ".join(choice.compatible) or _("none")
            )
        )
    choice.branch = branch
    choice.open_module = (
        BRANCHES[branch].open_module is not None and choice.open_capable
    )


# The BigLinux kernel metapackages (big-kernel): each follows one series, and
# its module metapackages move with it, so the series it brings next gets the
# module in the same update.
KERNEL_METAPACKAGES = ("linux-big", "linux-big-lts")


def branch_packages(
    branch: DriverBranch, installed: set[str], kernels: list[str]
) -> list[str]:
    """Installed packages of ``branch``: userspace, DKMS and the module package
    of each kernel. Kernels by pkgbase, not by a "linux" prefix, which would
    take linux-firmware-nvidia for a module."""
    names = set(branch.utils) | set(branch.lib32) | {branch.dkms}
    if branch.open_dkms:
        names.add(branch.open_dkms)
    modules = [branch.module] + ([branch.open_module] if branch.open_module else [])
    # The kernel metapackages' module metapackages depend on the module: they
    # go with it.
    owners = list(kernels) + list(KERNEL_METAPACKAGES)
    names |= {f"{owner}-{module}" for owner in owners for module in modules}
    return sorted(names & installed)


def installed_branch(installed: set[str]) -> str | None:
    """The NVIDIA branch whose userspace is installed, if any."""
    for name, branch in BRANCHES.items():
        if branch.utils[0] in installed:
            return name
    return None


# --------------------------------------------------------------------------
# Plan
# --------------------------------------------------------------------------


@dataclass
class GpuPlan:
    gpus: list[dict] = field(default_factory=list)
    hybrid: bool = False
    nonfree: bool = True
    nvidia: NvidiaChoice | None = None
    virtualization: str | None = None
    kernels: list[str] = field(default_factory=list)
    install: list[str] = field(default_factory=list)
    unavailable: list[str] = field(default_factory=list)
    services: list[str] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)
    # Commands that bring a freshly installed module up on the running system:
    # udev met the device before its driver existed (live session, GUI).
    load: list[list[str]] = field(default_factory=list)
    # Everything the machine should have, installed already or not.
    wanted: list[str] = field(default_factory=list)
    # Installed module metapackages of a kernel metapackage the repositories
    # are ahead of: wanted, never installed again (kernel_metapackages_in_step).
    kept: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# systemd-detect-virt answer -> guest packages and the units they need
VM_GUESTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "oracle": (("virtualbox-guest-utils",), ("vboxservice.service",)),
    "vmware": (("open-vm-tools", "xf86-input-vmmouse"), ("vmtoolsd.service",)),
    "kvm": (
        ("qemu-guest-agent", "spice-vdagent"),
        ("qemu-guest-agent.service", "spice-vdagentd.socket"),
    ),
    "qemu": (
        ("qemu-guest-agent", "spice-vdagent"),
        ("qemu-guest-agent.service", "spice-vdagentd.socket"),
    ),
}


def _load_broadcom_wl_ids(path: Path = BROADCOM_WL_IDS) -> set[str]:
    ids = set()
    for line in _read(path).splitlines():
        line = line.split("#", 1)[0].strip()
        if ":" in line:
            vendor, device = line.split(":", 1)
            ids.add(f"{_hex(vendor)}:{_hex(device)}")
    return ids


def _kernel_module_packages(
    kernels: list[str],
    module: str,
    dkms: str,
    repo: set[str],
    plan: GpuPlan,
    metas: list[str],
    installed: set[str],
) -> list[str]:
    """``<kernel>-<module>`` for each kernel, DKMS for kernels the repo lacks,
    and ``<meta>-<module>`` for each kernel metapackage of ``metas``. One the
    machine has for another kernel metapackage goes to ``plan.kept``."""
    packages, missing = [], []
    for kernel in kernels:
        name = f"{kernel}-{module}"
        if name in repo:
            packages.append(name)
        else:
            missing.append(kernel)
    for meta in KERNEL_METAPACKAGES:
        name = f"{meta}-{module}"
        if name in packages:
            continue
        if meta in metas and name in repo:
            packages.append(name)
        elif name in installed:
            plan.kept.append(name)
    if missing:
        packages.append(dkms)
        packages.extend(f"{kernel}-headers" for kernel in missing)
        plan.notes.append(
            _("no {module} package for {kernels}: building it with {dkms}").format(
                module=module, kernels=", ".join(missing), dkms=dkms
            )
        )
    return packages


def build_plan(
    devices: list[PciDevice],
    kernels: list[str],
    repo: set[str],
    *,
    nonfree: bool = True,
    virtualization: str | None = None,
    chips: dict[str, NvidiaChip] | None = None,
    broadcom_wl_ids: set[str] | None = None,
    installed: set[str] | None = None,
    nvidia_branch: str | None = None,
    wayland_only: bool = False,
    kernel_metas: list[str] | None = None,
) -> GpuPlan:
    """Everything the machine needs, as packages, units and files.

    ``repo`` is the set of package names the configured repositories offer
    (``pacman -Slq``); a wanted package outside it is reported, not installed,
    unless it is already in ``installed``. ``nvidia_branch`` replaces the
    recommended NVIDIA branch; ValueError when it does not drive the GPU.
    ``wayland_only``: the desktop has no X11 session, so a recommended branch
    without Wayland support gives way to nouveau; ``nvidia_branch`` still
    installs it. ``kernel_metas``: the installed kernel metapackages whose
    module metapackages come with a module (``kernel_metapackages_in_step``).
    """
    display = display_devices(devices)
    nvidia = nvidia_gpus(devices)
    # Hybrid means an Intel or AMD GPU next to the NVIDIA one; a server's BMC
    # VGA (ASPEED, Matrox) is no second GPU to switch to.
    others = [d for d in display if d.vendor in (VENDOR_INTEL, VENDOR_AMD)]
    plan = GpuPlan(
        gpus=[{**asdict(d), "vendor_name": d.vendor_name} for d in display],
        hybrid=bool(nvidia) and bool(others),
        nonfree=nonfree,
        virtualization=virtualization,
        kernels=list(kernels),
    )
    wanted: list[str] = []
    installed = installed or set()
    metas = list(kernel_metas or [])
    if nvidia_branch and not nvidia:
        raise ValueError(_("no NVIDIA GPU in this machine"))

    if nvidia and nonfree:
        choice = choose_nvidia(devices, chips if chips is not None else {})
        if nvidia_branch:
            force_branch(choice, nvidia_branch)
        elif wayland_only and choice.branch and not BRANCHES[choice.branch].wayland:
            plan.notes.append(
                _(
                    "NVIDIA {} has no Wayland support and no X11 session is "
                    "installed: keeping nouveau"
                ).format(choice.branch)
            )
            choice.declined, choice.branch = choice.branch, None
        plan.nvidia = choice
        for label in choice.unsupported:
            plan.notes.append(
                _("{}: no supported NVIDIA driver, keeping nouveau").format(label)
            )
        if choice.branch:
            branch = BRANCHES[choice.branch]
            wanted += branch.utils
            # With multilib, or already installed (multilib since disabled):
            # never dropped from under Steam and other 32-bit programs.
            if all(name in repo or name in installed for name in branch.lib32):
                wanted += branch.lib32
            if choice.open_module:
                module, dkms = branch.open_module, branch.open_dkms
            else:
                module, dkms = branch.module, branch.dkms
            wanted += _kernel_module_packages(
                kernels, module, dkms, repo, plan, metas, installed
            )
            plan.files[NVIDIA_MODULES_LOAD] = NVIDIA_MODULES_LOAD_TEXT
            # nvidia_drm pulls nvidia and nvidia_modeset in.
            plan.load.append(["modprobe", "nvidia_drm"])
            if not branch.wayland:
                plan.notes.append(
                    _("NVIDIA {} has no Wayland support: use an X11 session").format(
                        branch.name
                    )
                )
            if plan.hybrid:
                wanted += ["nvidia-prime", "switcheroo-control"]
                plan.services.append("switcheroo-control.service")
                if choice.runtime_pm:
                    plan.files[NVIDIA_POWER_UDEV] = NVIDIA_POWER_UDEV_RULES
                    plan.files[NVIDIA_POWER_MODPROBE] = NVIDIA_POWER_MODPROBE_TEXT
    if plan.hybrid and not (plan.nvidia and plan.nvidia.branch):
        # Two GPUs on free drivers: still offer "launch on the other GPU".
        wanted.append("switcheroo-control")
        plan.services.append("switcheroo-control.service")

    if nonfree:
        wl_ids = (
            broadcom_wl_ids if broadcom_wl_ids is not None else _load_broadcom_wl_ids()
        )
        if any(f"{d.vendor}:{d.device}" in wl_ids for d in devices):
            wanted += _kernel_module_packages(
                kernels, "broadcom-wl", "broadcom-wl-dkms", repo, plan, metas, installed
            )
            # As mhwd's broadcom-wl did: free the card from the open drivers.
            plan.load += [["modprobe", "-r", m] for m in BROADCOM_OPEN_MODULES]
            plan.load.append(["modprobe", "wl"])

    if virtualization in VM_GUESTS:
        packages, units = VM_GUESTS[virtualization]
        wanted += packages
        plan.services += units

    plan.wanted = list(dict.fromkeys(wanted))
    for name in plan.wanted:
        if name in repo:
            plan.install.append(name)
        elif name not in installed:
            plan.unavailable.append(name)
    plan.wanted += [name for name in plan.kept if name not in plan.wanted]
    return plan


# --------------------------------------------------------------------------
# Applying a plan
# --------------------------------------------------------------------------


def repo_packages(
    pacman_config: Path | None = None, root: Path | None = None
) -> set[str]:
    """Names the configured repositories offer (``pacman -Slq``)."""
    cmd = ["pacman", "-Slq"]
    if pacman_config:
        cmd += ["--config", str(pacman_config)]
    if root:
        cmd += ["--root", str(root)]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        _logger.warning("pacman -Slq failed: %s", error)
        return set()
    return {line.strip() for line in result.stdout.splitlines() if line.strip()}


def _pacman_field(cmd: list[str], name: str) -> str:
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env={**os.environ, "LC_ALL": "C"},
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        _logger.warning("%s failed: %s", " ".join(cmd), error)
        return ""
    for line in result.stdout.splitlines():
        key, _, value = line.partition(":")
        if key.strip() == name:
            return value.strip()
    return ""


def kernel_metapackages_in_step(
    pacman_config: Path | None = None, root: Path | None = None
) -> list[str]:
    """Installed kernel metapackages at the release the repositories offer.

    A module metapackage needs its kernel metapackage at its own release: with
    the repositories ahead, installing one would move the kernel metapackage,
    and the kernel, ahead of the system's update (keep-series adds it later).
    """
    options = (["--config", str(pacman_config)] if pacman_config else []) + (
        ["--root", str(root)] if root else []
    )
    metas = []
    for meta in KERNEL_METAPACKAGES:
        installed = _pacman_field(["pacman", "-Qi", *options, "--", meta], "Version")
        if installed and installed == _pacman_field(
            ["pacman", "-Si", *options, "--", meta], "Version"
        ):
            metas.append(meta)
    return metas


def removal_breaks(packages: list[str], root: Path | None = None) -> set[str] | None:
    """Installed packages whose dependencies removing ``packages`` would
    break, as pacman's own dry run (``pacman -Rp``) decides, other providers
    counted; None when pacman fails for another reason."""
    cmd = ["pacman", "-Rp", "--print-format", "%n"]
    cmd += (["--root", str(root)] if root else []) + packages
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=subprocess_env(),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        _logger.warning("pacman -Rp failed: %s", error)
        return None
    if result.returncode == 0:
        return set()
    # ":: removing nvidia-utils breaks dependency 'nvidia-utils' required by x"
    broken = {
        line.rsplit(" required by ", 1)[1].strip()
        for line in result.stdout.splitlines()
        if " breaks dependency " in line and " required by " in line
    }
    if not broken:
        _logger.warning("pacman -Rp failed: %s", result.stderr.strip())
    return broken or None


def installed_packages(root: Path | None = None) -> set[str]:
    cmd = ["pacman", "-Qq"] + (["--root", str(root)] if root else [])
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return set(result.stdout.split())


def write_atomically(target: Path, content: str, mode: int = 0o644) -> None:
    """Replace ``target`` whole: a crash or kill leaves the old file or the new
    one, never a truncated modprobe.d or xorg.conf.d file; without fsync a power
    cut may leave the new one empty. The staging name starts
    with a dot and does not end in .conf, which every reader of those
    directories skips. A symbolic link at ``target`` is replaced, not followed.
    Files take *mode* and new directories 0755, whatever the caller's umask:
    sessions read the autostart entries, users run ``gpu status``."""
    missing = [d for d in (target.parent, *target.parent.parents) if not d.exists()]
    for directory in reversed(missing):
        try:
            directory.mkdir()
        except FileExistsError:
            continue  # another writer made it meanwhile, with its own mode
        os.chmod(directory, 0o755)
    staged = target.with_name(f".{target.name}.{os.getpid()}")
    staged.unlink(missing_ok=True)
    # A writer killed between write and replace left its staging file.
    prefix = f".{target.name}."
    for leftover in target.parent.iterdir():
        pid = leftover.name.removeprefix(prefix)
        if not (
            leftover.name.startswith(prefix)
            and pid.isdigit()
            and not Path("/proc", pid).exists()
        ):
            continue
        try:
            owned = leftover.lstat().st_uid == os.geteuid()
        except FileNotFoundError:
            continue  # another writer cleared it first
        if owned:
            leftover.unlink(missing_ok=True)
    try:
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as staging:
            os.fchmod(staging.fileno(), mode)  # whatever the umask
            staging.write(content)
        os.replace(staged, target)  # noqa: TID251 - the owner of system-file replaces
    except OSError:
        staged.unlink(missing_ok=True)
        raise


def in_root(root: Path, relative: str, follow: bool = False) -> Path:
    """``root / relative`` as a chroot into ``root`` sees it: a symbolic link
    on the way, absolute or with "..", resolves inside ``root``, never into
    the running system. The last component is followed only with ``follow``,
    to read it; otherwise it is replaced or removed."""
    if root == Path("/"):
        return root / relative
    asked = Path(relative)
    pending = list(asked.parts if follow else asked.parent.parts)
    resolved: list[str] = []
    links = 0
    while pending:
        part = pending.pop(0)
        if part == "..":
            if resolved:
                resolved.pop()
            continue
        path = root.joinpath(*resolved, part)
        if not path.is_symlink():
            resolved.append(part)
            continue
        links += 1
        if links > 40:  # the kernel's own limit (ELOOP)
            raise OSError(f"{root / relative}: too many levels of symbolic links")
        link = Path(os.readlink(path))
        parts = list(link.parts)
        if link.is_absolute():
            # The anchor is "//" for a link starting with exactly two slashes.
            resolved, parts = [], parts[1:]
        pending = parts + pending
    if follow:
        return root.joinpath(*resolved)
    return root.joinpath(*resolved, asked.name)


def remove_files(root: Path, relatives: list[str]) -> list[str]:
    """Remove those of ``relatives`` that are files or links under ``root``;
    the ones removed, in order. A link is not followed: its target may exist
    only inside ``root``."""
    removed = []
    for relative in relatives:
        target = in_root(root, relative)
        if target.is_symlink() or target.is_file():
            target.unlink()
            removed.append(relative)
    return removed


def clear_mhwd_nvidia(root: Path, installed: set[str]) -> list[str]:
    """Undo what mhwd's NVIDIA profiles set up, as their post_remove does, and
    drop their records, once no NVIDIA driver is installed: nothing while one
    is (mhwd's 390xx, which this module does not manage) or while the package
    list is unknown (empty). Returns the files changed or removed."""
    if not installed or any(_NVIDIA_USERSPACE.fullmatch(name) for name in installed):
        return []
    pattern = in_root(root, f"{MHWD_PROFILES}/video-*nvidia*")
    profiles = sorted(p for p in pattern.parent.glob(pattern.name) if p.is_dir())
    if not profiles:
        return []
    changed = remove_files(root, list(MHWD_NVIDIA_FILES))
    link = in_root(root, MHWD_XORG_LINK)
    if link.is_symlink() and os.readlink(link).endswith("/mhwd.d/nvidia.conf"):
        link.unlink()
        changed.append(MHWD_XORG_LINK)
    for relative, prefixes in MHWD_NVIDIA_LINES.items():
        target = in_root(root, relative)
        if not target.is_file():
            continue
        lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if not line.startswith(prefixes)]
        if kept != lines:
            write_atomically(target, "".join(kept))
            changed.append(relative)
    for profile in profiles:
        shutil.rmtree(profile)
        changed.append(str(profile.relative_to(root)))
    return changed


def is_written(target: Path, content: str) -> bool:
    """``target`` already holds ``content`` as a file of its own: a link is
    replaced, since in another root it would be read through the running
    system."""
    return (
        not target.is_symlink()
        and target.is_file()
        and target.read_text(encoding="utf-8") == content
    )


def write_files(files: dict[str, str], root: Path = Path("/")) -> list[Path]:
    written = []
    for relative, content in files.items():
        target = in_root(root, relative)
        if is_written(target, content):
            continue
        write_atomically(target, content)
        written.append(target)
    return written


def pacman_install_command(
    packages: list[str], pacman_config: Path | None = None, root: Path | None = None
) -> list[str]:
    cmd = ["pacman", "-S", "--noconfirm", "--needed"]
    if pacman_config:
        cmd += ["--config", str(pacman_config)]
    if root:
        cmd += ["--root", str(root)]
    return cmd + list(packages)


def enable_units_command(
    units: list[str], root: Path | None = None, live: bool = False
) -> list[str]:
    """Turn units on: enabled in `root`; enabled and started without waiting on
    the running system (this runs during boot, before the display manager);
    only started in the live session, which keeps nothing, where enabling
    costs a daemon reload per unit on every boot."""
    if root and root != Path("/"):
        return ["systemctl", "--root", str(root), "enable", *units]
    if live:
        return ["systemctl", "start", "--no-block", *units]
    return ["systemctl", "enable", "--now", "--no-block", *units]
