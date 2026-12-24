"""
Big Driver Manager - Secure Boot (BigLinux)

Secure Boot with the BigLinux key comes from one package, big-secureboot
(big-comm/big-kernel). Installing it enables it: it puts Fedora's shim and a
GRUB signed with the BigLinux key in the ESP, adds their boot entry and
the kexec and IOMMU settings Easy Anti-Cheat checks, and schedules the key,
which the user confirms once on the blue screen of the next boot
(MokManager). Booted with Secure Boot, linux-big locks itself down. Removing
the package takes all that out again. So enabling is installing and
disabling is removing, both through the command line's usual pacman verbs.
Repairing an incomplete setup runs "big-secureboot enable" again, as root
through pkexec, the one call here that does not go through
big-driver-manager-cli.

The state is read without root, too:

- UEFI: /sys/firmware/efi exists.
- Secure Boot on: the SecureBoot EFI variable, which any user may read.
- The rest (loaders in the ESP, the boot entry, the key enrolled or still
  pending): root's, so big-secureboot records it at each boot and after each
  change in /run/big-secureboot/status.json, which any user may read. An
  installed package with no record never finished setting itself up, unless
  it predates the record (no big-secureboot-status.service): then what is
  in place cannot be read, and setting it up again is not offered.
"""

import json
import os
import stat
from pathlib import Path

from core.base_manager import BaseManager
from core.privileged import PKEXEC

PACKAGE = "big-secureboot"
# The password the package sets for the blue screen (big-secureboot enable).
MOK_PASSWORD = "big"

_EFI_DIR = Path("/sys/firmware/efi")
_SECURE_BOOT_VAR = _EFI_DIR / "efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c"
_DB_VAR = _EFI_DIR / "efivars/db-d719b2cb-3d3a-4596-a3bc-dad00e67656f"
_EFIVARS = _EFI_DIR / "efivars"
_RECORD = Path("/run/big-secureboot/status.json")
# Who must own the record and its folder: root, with only root's group
# allowed to write besides.
_RECORD_OWNER = 0
_RECORD_GROUP = 0
# A few hundred bytes in practice.
_RECORD_MAX_SIZE = 64 * 1024
# Ships with the big-secureboot that writes _RECORD; older ones write none.
_RECORDING_UNIT = Path("/usr/lib/systemd/system/big-secureboot-status.service")
# shim is signed with Microsoft's CAs for other systems. "Secured-core" PCs
# leave both out of db until "Allow Microsoft 3rd Party UEFI CA" is turned
# on in the firmware settings: shim would never start there.
_THIRD_PARTY_CAS = (b"Microsoft Corporation UEFI CA 2011", b"Microsoft UEFI CA 2023")
# Room the key and the request take in the firmware's variable storage,
# with margin (the same figure big-secureboot checks).
NVRAM_NEEDED = 8192

# States, in the order a user goes through them.
UNAVAILABLE = "unavailable"  # no package, or no Secure Boot in the firmware
NO_CA = "no_ca"  # the firmware does not accept shim: an option to turn on first
CA_LOST = "ca_lost"  # installed, but the firmware no longer accepts shim
NO_SPACE = "no_space"  # no room in the firmware for the key
OFF = "off"  # can be enabled
FAILED = "failed"  # installed, but the loaders or the boot entry are missing
UNREPORTED = "unreported"  # installed by a big-secureboot that records nothing
NO_KERNEL = "no_kernel"  # set up, but no kernel signed with the BigLinux key
KEY_MISSING = "key_missing"  # set up, but the key is neither enrolled nor requested
PENDING = "pending"  # the key waits for the blue screen of the next boot
SB_OFF = "sb_off"  # key enrolled: Secure Boot to turn on in the firmware
ACTIVE = "active"  # Secure Boot on with the BigLinux key: locked down


def secure_boot_enabled(var: Path = _SECURE_BOOT_VAR) -> bool:
    """The SecureBoot variable: 4 bytes of attributes, then 1 when on."""
    try:
        data = var.read_bytes()
    except OSError:
        return False
    return len(data) >= 5 and data[4] == 1


def firmware_trusts_shim(var: Path = _DB_VAR) -> bool:
    """db holds one of the CAs shim is signed with. No db (setup mode, or
    not readable) tells nothing yet, so it does not block."""
    try:
        data = var.read_bytes()
    except OSError:
        return True
    return any(ca in data for ca in _THIRD_PARTY_CAS)


def nvram_free(path: Path = _EFIVARS) -> int | None:
    """Free bytes in the firmware's variable storage, as efivarfs reports
    it; None when the kernel does not."""
    try:
        info = os.statvfs(path)
    except OSError:
        return None
    if not info.f_blocks:
        return None
    return info.f_bavail * info.f_frsize


def _only_root_writes(info: os.stat_result) -> bool:
    others_write = info.st_mode & 0o002
    group_writes = info.st_mode & 0o020 and info.st_gid != _RECORD_GROUP
    return info.st_uid == _RECORD_OWNER and not others_write and not group_writes


def read_record(path: Path = _RECORD) -> dict | None:
    """What big-secureboot recorded as root; None when there is no record, it
    cannot be read, or someone other than root could have written it."""
    try:
        if not _only_root_writes(path.parent.stat()):
            return None
        # Non-blocking: opening a FIFO would wait for a writer.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with open(fd, "rb") as file:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not _only_root_writes(info):
                return None
            data = file.read(_RECORD_MAX_SIZE + 1)
        if len(data) > _RECORD_MAX_SIZE:
            return None
        record = json.loads(data)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def state(
    *,
    uefi: bool,
    available: bool,
    installed: bool,
    secure_boot: bool,
    supported: bool = True,
    trusts_shim: bool = True,
    free: int | None = None,
    record: dict | None = None,
    records: bool = True,
) -> str:
    """Where a machine is on the way to the anti-cheat boot."""
    if not uefi or not (available or installed):
        return UNAVAILABLE
    if not installed:
        if not supported:
            return UNAVAILABLE
        if not trusts_shim:
            return NO_CA
        if free is not None and free < NVRAM_NEEDED:
            return NO_SPACE
        return OFF
    # A record left by a newer big-secureboot, downgraded since, is stale.
    if not records:
        return UNREPORTED
    # Neither a firmware refusing shim nor a missing signed kernel is
    # something setting up again can fix, and either stops it before the
    # loaders go in, sometimes before the record is written: the firmware can
    # be read here, the kernels only once the record names them.
    if not record:
        if secure_boot:
            # Started through shim with Secure Boot on: the setup works, its
            # record is only late (the status service not run yet, or off).
            return ACTIVE
        return FAILED if trusts_shim else CA_LOST
    if record.get("firmware_trusts_shim") == "no":
        return CA_LOST
    if record.get("signed_kernel") != "yes":
        return NO_KERNEL
    key = record.get("key")
    # Firmware with a full variable store refuses the boot entry, and the
    # fallback path starts the same chain. Only a system running with Secure
    # Boot on proves that no other entry comes before it.
    starts = record.get("boot_entry") == "yes" or (
        secure_boot and record.get("fallback") == "yes" and key == "enrolled"
    )
    if record.get("loaders") != "yes" or not starts:
        return FAILED
    if key == "pending":
        return PENDING
    if key != "enrolled":
        return KEY_MISSING
    return ACTIVE if secure_boot else SB_OFF


class SecureBootManager(BaseManager):
    """Reads the state, installs or removes big-secureboot, and repairs it."""

    def __init__(self, package_manager, repo_packages, **kwargs) -> None:
        """*package_manager* answers is_package_installed(); *repo_packages*
        returns the names the repositories offer (fetch_repo_package_set)."""
        super().__init__(**kwargs)
        self._packages = package_manager
        self._repo_packages = repo_packages

    def current_state(self) -> str:
        return state(
            uefi=_EFI_DIR.is_dir(),
            # Firmware with Secure Boot has the variable, on or off.
            supported=_SECURE_BOOT_VAR.exists(),
            available=PACKAGE in self._repo_packages(),
            installed=self._packages.is_package_installed(PACKAGE),
            secure_boot=secure_boot_enabled(_SECURE_BOOT_VAR),
            trusts_shim=firmware_trusts_shim(_DB_VAR),
            free=nvram_free(_EFIVARS),
            record=read_record(_RECORD),
            records=_RECORDING_UNIT.exists(),
        )

    def enable(self, **callbacks) -> None:
        """Install big-secureboot through Pamac, which asks first; its install
        script enables it."""
        self.run_pamac_installer(install=[PACKAGE], **callbacks)

    def repair(self, **callbacks) -> None:
        """Run big-secureboot enable again, as root: it puts back what is
        missing and requests the key again when it was lost."""
        self._thread_launcher(
            self._run_command,
            (
                [PKEXEC, "/usr/bin/big-secureboot", "enable"],
                callbacks.get("status_callback"),
                callbacks.get("output_callback"),
                callbacks.get("complete_callback"),
                "Secure Boot",
            ),
        )

    def disable(self, **callbacks) -> None:
        """Remove big-secureboot alone through Pamac: its dependencies
        (mokutil, efibootmgr) may serve something else."""
        self.run_pamac_installer(remove=[PACKAGE], **callbacks)
