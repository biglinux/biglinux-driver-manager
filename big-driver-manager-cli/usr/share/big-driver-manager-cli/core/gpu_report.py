"""What ``gpu detect``, ``gpu status`` and ``gpu plan`` show."""

from __future__ import annotations

from collections.abc import Collection
from pathlib import Path

from core import (
    gpu_fallback,
    gpu_mode,
    gpu_plan,
    kernel_packages,
    nvidia_branches,
    pci,
    running_system,
    term,
    video_diagnosis,
)
from core.i18n import _

_VENDOR_COLORS = {"nvidia": "green", "intel": "blue", "amd": "red"}


def _yes_no(value: bool) -> str:
    return term.style(_("yes"), "bold", "green") if value else term.dim(_("no"))


def _gpu_rows(gpus: list[dict]) -> list[list[str]]:
    rows = []
    for item in gpus:
        vendor = item["vendor_name"]
        name = pci.device_name(item["slot"]) or f"[{item['vendor']}:{item['device']}]"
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


def describe_plan(plan: gpu_plan.GpuPlan) -> None:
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


_MODE_TEXT = {
    "hybrid": video_diagnosis.N_(
        "the integrated GPU draws the screen, NVIDIA on demand (prime-run)"
    ),
    "nvidia": video_diagnosis.N_("NVIDIA draws the screen (Xorg sessions)"),
    "integrated": video_diagnosis.N_("NVIDIA turned off"),
}


def detect_info() -> dict:
    devices = pci.display_devices(pci.scan_pci())
    return {
        "gpus": [{**d.__dict__, "vendor_name": d.vendor_name} for d in devices],
        "hybrid": pci.is_hybrid(devices),
        "kernels": kernel_packages.installed_kernels(),
        "virtualization": running_system.detect_virtualization(),
    }


def show_detect(info: dict) -> None:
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


def status_info(installed: Collection[str]) -> dict:
    devices = pci.scan_pci()
    return {
        "mode": gpu_mode.read_mode(),
        "nvidia_fallback": gpu_fallback.recorded(),
        "nvidia_fallback_persisted": gpu_fallback.persisted_reason(Path("/")),
        "nvidia_in_use": gpu_fallback.nvidia_in_use(devices),
        "hybrid": pci.is_hybrid(devices),
        "nvidia": bool(pci.nvidia_gpus(devices)),
        "nvidia_driver": nvidia_branches.installed_branch(installed),
    }


def show_status(info: dict) -> None:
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
