"""Graphics cards, NVIDIA's chip table and a repository for the tests."""

from pathlib import Path

from core.gpu_plan import build_plan
from core.nvidia_branches import NvidiaChip
from core.pci import PciDevice

VGA = 0x030000
THREE_D = 0x030200

INTEL = PciDevice("0000:00:02.0", "8086", "a7a0", VGA, boot_vga=True, driver="i915")
AMD = PciDevice("0000:05:00.0", "1002", "1681", VGA, boot_vga=True, driver="amdgpu")
ADA = PciDevice("0000:01:00.0", "10de", "28a0", VGA)  # RTX 4060 Laptop
AMPERE_3D = PciDevice("0000:01:00.0", "10de", "25a2", THREE_D)  # RTX 3050 Mobile
PASCAL = PciDevice("0000:02:00.0", "10de", "1c03", VGA)  # GTX 1060
KEPLER = PciDevice("0000:03:00.0", "10de", "1004", VGA)  # GTX 780
FERMI = PciDevice("0000:01:00.0", "10de", "1082", VGA)  # GTX 560 Ti
UNKNOWN = PciDevice("0000:01:00.0", "10de", "ffff", VGA)
BROADCOM = PciDevice("0000:03:00.0", "14e4", "43b1", 0x028000)
AUDIO = PciDevice("0000:01:00.1", "10de", "22be", 0x040300)
HYBRID = [INTEL, ADA]
ON_NVIDIA = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nvidia")]
ON_NOUVEAU = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")]

CHIPS = {
    "28a0": NvidiaChip(
        "28a0", "RTX 4060 Laptop", None, frozenset({"kernelopen", "runtimepm"})
    ),
    "25a2": NvidiaChip(
        "25a2", "RTX 3050 Mobile", None, frozenset({"kernelopen", "runtimepm"})
    ),
    "1c03": NvidiaChip("1c03", "GTX 1060", "580.xx", frozenset({"runtimepm"})),
    "1004": NvidiaChip("1004", "GTX 780", "470.xx", frozenset()),
    "1082": NvidiaChip("1082", "GTX 560 Ti", "390.xx", frozenset()),
}

KERNELS = ["linux-big", "linux618"]


def repo(*extra):
    names = {
        "nvidia-utils",
        "nvidia-settings",
        "lib32-nvidia-utils",
        "nvidia-580xx-utils",
        "nvidia-580xx-settings",
        "lib32-nvidia-580xx-utils",
        "nvidia-470xx-utils",
        "nvidia-470xx-settings",
        "lib32-nvidia-470xx-utils",
        "nvidia-dkms",
        "nvidia-open-dkms",
        "nvidia-580xx-dkms",
        "nvidia-470xx-dkms",
        "nvidia-prime",
        "switcheroo-control",
        "broadcom-wl-dkms",
        "virtualbox-guest-utils",
        "open-vm-tools",
        "xf86-input-vmmouse",
        "qemu-guest-agent",
        "spice-vdagent",
        "linux618-headers",
        "linux-big-headers",
    }
    for kernel in KERNELS:
        for module in (
            "nvidia",
            "nvidia-open",
            "nvidia-580xx",
            "nvidia-580xx-open",
            "nvidia-470xx",
            "broadcom-wl",
        ):
            names.add(f"{kernel}-{module}")
    return names | set(extra)


def plan_for(devices, **kwargs):
    kwargs.setdefault("chips", CHIPS)
    return build_plan(
        devices, kwargs.pop("kernels", KERNELS), kwargs.pop("repo", repo()), **kwargs
    )


def with_display_managers(root: Path, *names: str) -> None:
    markers = {"lightdm": "etc/lightdm", "sddm": "usr/bin/sddm", "gdm": "usr/share/gdm"}
    for name in names:
        path = root / markers[name]
        if name == "sddm":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("")
        else:
            path.mkdir(parents=True, exist_ok=True)
