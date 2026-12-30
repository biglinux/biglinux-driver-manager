"""What a machine needs for its graphics: packages, units and system files.

The NVIDIA branch comes from ``nvidia_branches``. The module packages come from
the installed kernels, by the ``pkgbase`` file each one puts in
/usr/lib/modules/<version>/, so any kernel gets its own
(``<pkgbase>-nvidia-open``) with no list of kernel names to keep up to date.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core import kernel_packages, nvidia_branches, pacman, pci
from core.driver_database import ASSETS, read_ids
from core.i18n import _

_BROADCOM_WL_IDS = ASSETS / "device-ids" / "broadcom-wl" / "pci.ids"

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


@dataclass
class GpuPlan:
    gpus: list[dict] = field(default_factory=list)
    hybrid: bool = False
    nonfree: bool = True
    nvidia: nvidia_branches.NvidiaChoice | None = None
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

    @property
    def branch(self) -> nvidia_branches.DriverBranch | None:
        """The NVIDIA branch it installs; None when no card gets one."""
        if self.nvidia is None or self.nvidia.branch is None:
            return None
        return nvidia_branches.BRANCHES[self.nvidia.branch]

    @property
    def declined(self) -> str | None:
        """The NVIDIA branch it leaves out for nouveau (NvidiaChoice)."""
        return self.nvidia.declined if self.nvidia else None

    def to_dict(self) -> dict:
        return asdict(self)


_QEMU_GUEST = (
    ("qemu-guest-agent", "spice-vdagent"),
    ("qemu-guest-agent.service", "spice-vdagentd.socket"),
)
# systemd-detect-virt answer -> guest packages and the units they need
VM_GUESTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "oracle": (("virtualbox-guest-utils",), ("vboxservice.service",)),
    "vmware": (("open-vm-tools", "xf86-input-vmmouse"), ("vmtoolsd.service",)),
    "kvm": _QEMU_GUEST,
    "qemu": _QEMU_GUEST,
}


def _kernel_module_packages(
    kernels: list[str],
    module: str,
    dkms: str,
    repo: Collection[str],
    plan: GpuPlan,
    metas: list[str],
    installed: Collection[str],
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
    for meta in kernel_packages.KERNEL_METAPACKAGES:
        name = kernel_packages.module_metapackage(meta, module)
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


def _choose_branch(
    devices: list[pci.PciDevice],
    chips: dict[str, nvidia_branches.NvidiaChip],
    forced: str | None,
    wayland_only: bool,
    plan: GpuPlan,
) -> nvidia_branches.NvidiaChoice:
    """The NVIDIA branch the plan installs; why nouveau stays goes to its notes."""
    choice = nvidia_branches.choose_nvidia(devices, chips)
    if forced:
        nvidia_branches.force_branch(choice, forced)
    elif (
        choice.branch
        and wayland_only
        and not nvidia_branches.BRANCHES[choice.branch].wayland
    ):
        plan.notes.append(
            _(
                "NVIDIA {} has no Wayland support and no X11 session is "
                "installed: keeping nouveau"
            ).format(choice.branch)
        )
        choice.declined, choice.branch = choice.branch, None
    for label in choice.unsupported:
        plan.notes.append(
            _("{}: no supported NVIDIA driver, keeping nouveau").format(label)
        )
    return choice


def _opencl_in_place_of(
    branch: nvidia_branches.DriverBranch,
    installed: Collection[str],
    available: Collection[str],
) -> dict[str, list[str]]:
    """The branch's OpenCL packages, 64 and 32 bits, each with the installed
    ones, of any branch, whose place it takes. One nobody installed stays out."""
    in_place_of = {}
    for prefix in ("", "lib32-"):
        names = [prefix + b.opencl for b in nvidia_branches.BRANCHES.values()]
        present = [name for name in names if name in installed]
        if present and prefix + branch.opencl in available:
            in_place_of[prefix + branch.opencl] = present
    return in_place_of


def _nvidia_packages(
    plan: GpuPlan, repo: Collection[str], metas: list[str], installed: Collection[str]
) -> list[str]:
    """The packages of the branch chosen; its files, units and notes go to the
    plan."""
    choice, branch = plan.nvidia, plan.branch
    packages = list(branch.utils)
    # With multilib, or already installed (multilib since disabled): never
    # dropped from under Steam and other 32-bit programs.
    if all(name in repo or name in installed for name in branch.lib32):
        packages += branch.lib32
    packages += _opencl_in_place_of(branch, installed, repo)
    module, dkms = branch.flavor(choice.open_module)
    packages += _kernel_module_packages(
        plan.kernels, module, dkms, repo, plan, metas, installed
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
        packages += ["nvidia-prime", "switcheroo-control"]
        plan.services.append("switcheroo-control.service")
        if choice.runtime_pm:
            plan.files[NVIDIA_POWER_UDEV] = NVIDIA_POWER_UDEV_RULES
            plan.files[NVIDIA_POWER_MODPROBE] = NVIDIA_POWER_MODPROBE_TEXT
    return packages


def _broadcom_packages(
    plan: GpuPlan, repo: Collection[str], metas: list[str], installed: Collection[str]
) -> list[str]:
    # As mhwd's broadcom-wl did: free the card from the open drivers.
    plan.load += [["modprobe", "-r", m] for m in BROADCOM_OPEN_MODULES]
    plan.load.append(["modprobe", "wl"])
    return _kernel_module_packages(
        plan.kernels, "broadcom-wl", "broadcom-wl-dkms", repo, plan, metas, installed
    )


def build_plan(
    devices: list[pci.PciDevice],
    kernels: list[str],
    repo: Collection[str],
    *,
    nonfree: bool = True,
    virtualization: str | None = None,
    chips: dict[str, nvidia_branches.NvidiaChip] | None = None,
    installed: Collection[str] = (),
    nvidia_branch: str | None = None,
    wayland_only: bool = False,
    kernel_metas: list[str] | None = None,
) -> GpuPlan:
    """Everything the machine needs, as packages, units and files.

    ``repo`` has the names of the packages the configured repositories offer;
    a wanted package outside it is reported, not installed, unless it is
    already in ``installed``. ``nvidia_branch`` replaces the
    recommended NVIDIA branch; ValueError when it does not drive the GPU.
    ``wayland_only``: the desktop has no X11 session, so a recommended branch
    without Wayland support gives way to nouveau; ``nvidia_branch`` still
    installs it. ``kernel_metas``: the installed kernel metapackages whose
    module metapackages come with a module (``kernel_metapackages_in_step``).
    """
    nvidia = pci.nvidia_gpus(devices)
    plan = GpuPlan(
        gpus=[
            {**asdict(d), "vendor_name": d.vendor_name}
            for d in pci.display_devices(devices)
        ],
        hybrid=pci.is_hybrid(devices),
        nonfree=nonfree,
        virtualization=virtualization,
        kernels=list(kernels),
    )
    wanted: list[str] = []
    metas = list(kernel_metas or [])
    if nvidia_branch and not nvidia:
        raise ValueError(_("no NVIDIA GPU in this machine"))

    if nvidia and nonfree:
        plan.nvidia = _choose_branch(
            devices, chips or {}, nvidia_branch, wayland_only, plan
        )
        if plan.branch:
            wanted += _nvidia_packages(plan, repo, metas, installed)
    if plan.hybrid and not plan.branch:
        # Two GPUs on free drivers: still offer "launch on the other GPU".
        wanted.append("switcheroo-control")
        plan.services.append("switcheroo-control.service")

    if nonfree and not read_ids(_BROADCOM_WL_IDS).isdisjoint(d.id for d in devices):
        wanted += _broadcom_packages(plan, repo, metas, installed)

    if virtualization in VM_GUESTS:
        packages, units = VM_GUESTS[virtualization]
        wanted += packages
        plan.services += units

    _sort_wanted(plan, wanted, repo, installed)
    return plan


def _sort_wanted(
    plan: GpuPlan, wanted: list[str], repo: Collection[str], installed: Collection[str]
) -> None:
    plan.wanted = list(dict.fromkeys(wanted))
    for name in plan.wanted:
        if name in repo:
            plan.install.append(name)
        elif name not in installed:
            plan.unavailable.append(name)
    plan.wanted += [name for name in plan.kept if name not in plan.wanted]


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
    # QEMU's units are static, which systemctl would explain in ten lines.
    if root and root != Path("/"):
        return ["systemctl", "--root", str(root), "enable", "--no-warn", *units]
    if live:
        return ["systemctl", "start", "--no-block", *units]
    return ["systemctl", "enable", "--now", "--no-block", "--no-warn", *units]


def packages_to_replace(
    plan: GpuPlan,
    installed: Collection[str],
    kernels: list[str],
    pacman_root: Path | None = None,
) -> tuple[list[str], set[str]]:
    """NVIDIA packages installed now that the plan does not keep: another
    branch, or the other module flavor (open/proprietary) of the same one.
    They conflict with the plan's packages, and pacman --noconfirm answers
    no to removing a conflicting package, so they go first. A plan that
    declines the only branch for nouveau keeps none of them.

    With them, the installed packages outside them that removing them would
    break (CUDA), which stop the switch. Only the switch to nouveau leaves
    nothing in their place, so only it asks pacman."""
    if not plan.declined:
        if not plan.branch:
            return [], set()
        # What the plan wants, installed already or not (a lib32 package whose
        # multilib repository is gone is wanted, not something to remove).
        keep = set(plan.install) | set(plan.wanted)
        installed_now = nvidia_branches.installed_nvidia_packages(installed, kernels)
        for present in _opencl_in_place_of(plan.branch, installed, keep).values():
            installed_now += present
        return [p for p in installed_now if p not in keep], set()
    packages = nvidia_branches.nvidia_removal(installed, kernels)
    if not packages:
        return [], set()
    # The branch's own dependents (opencl-nvidia-470xx) go with it.
    broken = pacman.removal_breaks(packages, pacman_root)
    while broken and (dependents := sorted(n for n in broken if plan.declined in n)):
        packages = packages + dependents
        broken = pacman.removal_breaks(packages, pacman_root)
    return packages, broken


def essential_missing(plan: GpuPlan) -> list[str]:
    """NVIDIA packages the repositories lack and the driver cannot work
    without: its userspace, and a module (or DKMS and headers) per kernel."""
    branch = plan.branch
    if not branch:
        return []
    essential = {branch.utils[0], branch.dkms, branch.open_dkms}
    return [
        name
        for name in plan.unavailable
        if name in essential
        or any(name.startswith(kernel + "-") for kernel in plan.kernels)
    ]


def kernel_packages_missing(plan: GpuPlan, installed: Collection[str]) -> list[str]:
    """Driver packages a kernel of the plan still lacks (module, DKMS,
    headers), those the repositories lack too included. A card that runs the
    open module takes either flavor of the branch's; an older one only the
    proprietary."""
    if not (plan.nvidia and plan.branch):
        return []
    flavors = {
        plan.branch.flavor(open_module)
        for open_module in (False, plan.nvidia.open_capable)
    }
    modules = {module for module, _dkms in flavors}
    dkms = {dkms for _module, dkms in flavors}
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
