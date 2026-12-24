"""core.secureboot: the Secure Boot state, read without root, and the two
operations, which go through the command line's usual pacman verbs."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import secureboot
from core.secureboot import (
    ACTIVE,
    CA_LOST,
    FAILED,
    KEY_MISSING,
    NO_CA,
    NO_KERNEL,
    NO_SPACE,
    NVRAM_NEEDED,
    OFF,
    PACKAGE,
    PENDING,
    SB_OFF,
    UNAVAILABLE,
    UNREPORTED,
    SecureBootManager,
    firmware_trusts_shim,
    nvram_free,
    read_record,
    secure_boot_enabled,
    state,
)

# What big-secureboot records once it set itself up, with the key requested.
SET_UP = {
    "loaders": "yes",
    "boot_entry": "yes",
    "signed_kernel": "yes",
    "key": "pending",
}


def _state(**overrides):
    values = {"uefi": True, "available": True, "installed": False, "secure_boot": False}
    values.update(overrides)
    return state(**values)


class TestState(unittest.TestCase):
    def test_hidden_without_uefi(self):
        self.assertEqual(_state(uefi=False, installed=True), UNAVAILABLE)

    def test_hidden_where_the_package_does_not_exist(self):
        self.assertEqual(_state(available=False), UNAVAILABLE)

    def test_installed_counts_even_if_no_repository_has_it(self):
        self.assertEqual(
            _state(available=False, installed=True, record=SET_UP), PENDING
        )

    def test_the_way_to_the_anti_cheat_boot(self):
        enrolled = {**SET_UP, "key": "enrolled"}
        self.assertEqual(_state(), OFF)
        self.assertEqual(_state(installed=True, record=SET_UP), PENDING)
        self.assertEqual(_state(installed=True, record=enrolled), SB_OFF)
        self.assertEqual(
            _state(installed=True, record=enrolled, secure_boot=True), ACTIVE
        )

    def test_a_blocker_is_named_before_a_broken_setup(self):
        """Guards: regression: enable stopped by a missing signed kernel offered
        to set it up again, which stops the same way."""
        stopped = {**SET_UP, "loaders": "no", "boot_entry": "no"}
        self.assertEqual(
            _state(installed=True, record={**stopped, "signed_kernel": "no"}),
            NO_KERNEL,
        )
        self.assertEqual(
            _state(installed=True, record={**stopped, "firmware_trusts_shim": "no"}),
            CA_LOST,
        )

    def test_record_others_could_write_is_refused(self):
        """Guards: security refusal: a status file in a folder another user can
        write would let them pick what the card offers to run as root."""
        root = _temporary_dir(self)
        record = root / "status.json"
        record.write_text('{"key": "enrolled"}', encoding="utf-8")
        record.chmod(0o644)
        root.chmod(0o755)
        mine = (
            patch.object(secureboot, "_RECORD_OWNER", os.getuid()),
            patch.object(secureboot, "_RECORD_GROUP", os.getgid()),
        )
        with mine[0], mine[1]:
            self.assertEqual(read_record(record), {"key": "enrolled"})
            root.chmod(0o775)  # written by the owner's group: still trusted
            self.assertEqual(read_record(record), {"key": "enrolled"})
            with patch.object(secureboot, "_RECORD_GROUP", os.getgid() + 1):
                self.assertIsNone(read_record(record))
            root.chmod(0o755)
            real_fstat = os.fstat

            def everyone_writes(fd):
                info = real_fstat(fd)
                return os.stat_result((info.st_mode | 0o002, *tuple(info)[1:]))

            with patch.object(secureboot.os, "fstat", everyone_writes):
                self.assertIsNone(read_record(record))
        with patch.object(secureboot, "_RECORD_OWNER", os.getuid() + 1):
            self.assertIsNone(read_record(record))  # owned by someone else

    def test_record_not_a_small_file_is_refused(self):
        """Guards: security refusal: a FIFO would hang the card's refresh and
        a link or a huge file would be read in its place. Each holds a record
        that would be accepted in a small regular file."""
        root = _temporary_dir(self)
        target = root / "target.json"
        target.write_text('{"key": "enrolled"}', encoding="utf-8")
        (root / "link.json").symlink_to(target)
        fifo = root / "fifo.json"
        os.mkfifo(fifo)
        writer = os.open(fifo, os.O_RDWR | os.O_NONBLOCK)
        self.addCleanup(os.close, writer)
        os.write(writer, target.read_bytes())
        (root / "huge.json").write_text(
            target.read_text(encoding="utf-8") + " " * secureboot._RECORD_MAX_SIZE,
            encoding="utf-8",
        )
        with (
            patch.object(secureboot, "_RECORD_OWNER", os.getuid()),
            patch.object(secureboot, "_RECORD_GROUP", os.getgid()),
        ):
            self.assertEqual(read_record(target), {"key": "enrolled"})
            for name in ("link.json", "fifo.json", "huge.json"):
                with self.subTest(name):
                    self.assertIsNone(read_record(root / name))

    def test_late_record_with_secure_boot_on_is_active(self):
        """Guards: regression: a working setup opened before its status
        service ran was told it would not start."""
        self.assertEqual(_state(installed=True, secure_boot=True), ACTIVE)

    def test_old_helper_without_record_is_not_failed(self):
        """Guards: regression: a working setup by big-secureboot 1.2.0, which
        writes no record, offered to set it up again."""
        self.assertEqual(_state(installed=True, records=False), UNREPORTED)
        # A record a newer big-secureboot left before a downgrade is stale.
        self.assertEqual(
            _state(installed=True, records=False, record=SET_UP), UNREPORTED
        )

    def test_a_setup_that_did_not_finish_is_not_shown_as_pending(self):
        # Secure Boot turned on now would not start: the card must say so.
        self.assertEqual(_state(installed=True), FAILED)
        self.assertEqual(
            _state(installed=True, record={**SET_UP, "boot_entry": "no"}), FAILED
        )
        self.assertEqual(
            _state(
                installed=True, record={**SET_UP, "loaders": "no"}, secure_boot=True
            ),
            FAILED,
        )

    def test_fallback_starts_without_a_boot_entry(self):
        """Guards: regression: firmware that refuses the boot entry kept the
        card offering a set up that could not change it."""
        fallback = {**SET_UP, "boot_entry": "no", "fallback": "yes"}
        enrolled = {**fallback, "key": "enrolled"}
        self.assertEqual(
            _state(installed=True, record=enrolled, secure_boot=True), ACTIVE
        )
        # With Secure Boot off, an unsigned GRUB may be the first entry.
        self.assertEqual(_state(installed=True, record=enrolled), FAILED)
        for record in (fallback, {**enrolled, "fallback": "no"}):
            with self.subTest(record=record):
                self.assertEqual(
                    _state(installed=True, record=record, secure_boot=True), FAILED
                )

    def test_no_signed_kernel_blocks(self):
        # With no kernel the CA signed, turning Secure Boot on stops the boot.
        unsigned = {**SET_UP, "key": "enrolled", "signed_kernel": "no"}
        self.assertEqual(_state(installed=True, record=unsigned), NO_KERNEL)

    def test_firmware_refusing_shim_after_setup(self):
        # The third-party CA turned off once set up: shim would not start.
        refused = {**SET_UP, "key": "enrolled", "firmware_trusts_shim": "no"}
        self.assertEqual(_state(installed=True, record=refused), CA_LOST)
        # Enable stopped before writing its record: the firmware says why.
        self.assertEqual(_state(installed=True, trusts_shim=False), CA_LOST)

    def test_a_key_skipped_on_the_blue_screen_is_missing(self):
        self.assertEqual(
            _state(installed=True, record={**SET_UP, "key": "missing"}), KEY_MISSING
        )

    def test_firmware_that_would_refuse_shim_blocks_enabling(self):
        self.assertEqual(_state(trusts_shim=False), NO_CA)
        self.assertEqual(_state(free=NVRAM_NEEDED - 1), NO_SPACE)
        self.assertEqual(_state(free=NVRAM_NEEDED), OFF)
        self.assertEqual(_state(free=None), OFF)  # not reported: no block

    def test_a_record_outranks_the_live_checks(self):
        self.assertEqual(
            _state(installed=True, trusts_shim=False, free=0, record=SET_UP), PENDING
        )

    def test_secure_boot_alone_is_not_ours(self):
        # Secure Boot on with another distribution's chain: still to enable.
        self.assertEqual(_state(secure_boot=True), OFF)


def _temporary_dir(test: unittest.TestCase) -> Path:
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    return Path(directory.name)


class TestReading(unittest.TestCase):
    def setUp(self):
        self.dir = _temporary_dir(self)

    def file(self, name, data):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_secure_boot_variable(self):
        attributes = b"\x06\x00\x00\x00"
        self.assertTrue(secure_boot_enabled(self.file("on", attributes + b"\x01")))
        self.assertFalse(secure_boot_enabled(self.file("off", attributes + b"\x00")))
        self.assertFalse(secure_boot_enabled(self.file("short", b"\x06")))
        self.assertFalse(secure_boot_enabled(self.dir / "missing"))


class TestFirmware(unittest.TestCase):
    def setUp(self):
        self.dir = _temporary_dir(self)

    def test_db_with_either_third_party_ca(self):
        for ca in (b"Microsoft Corporation UEFI CA 2011", b"Microsoft UEFI CA 2023"):
            db = self.dir / "db"
            db.write_bytes(b"\x00junk" + ca + b"junk")
            self.assertTrue(firmware_trusts_shim(db))

    def test_db_with_only_windows_cas(self):
        db = self.dir / "db"
        db.write_bytes(b"Microsoft Windows Production PCA 2011 Windows UEFI CA 2023")
        self.assertFalse(firmware_trusts_shim(db))

    def test_no_db_does_not_block(self):
        self.assertTrue(firmware_trusts_shim(self.dir / "missing"))

    def test_free_space_of_a_real_file_system_and_of_none(self):
        self.assertIsInstance(nvram_free(self.dir), int)
        self.assertIsNone(nvram_free(self.dir / "missing"))


class _Installed:
    def __init__(self, names):
        self.names = names

    def is_package_installed(self, name):
        return name in self.names


class TestManager(unittest.TestCase):
    def manager(self, installed=(), repo=(PACKAGE,)):
        calls = []
        manager = SecureBootManager(
            _Installed(set(installed)),
            lambda: set(repo),
            thread_launcher=lambda target, args: calls.append(args[:2]),
        )
        return manager, calls

    def test_enable_installs_and_disable_removes_only_the_package(self):
        # One Pamac transaction each, which shows it and asks.
        manager, calls = self.manager()
        manager.enable()
        manager.disable()
        self.assertEqual(calls, [([PACKAGE], []), ([], [PACKAGE])])

    def test_not_offered_where_the_firmware_has_no_secure_boot(self):
        manager, _calls = self.manager()
        root = _temporary_dir(self)
        with (
            patch.object(secureboot, "_EFI_DIR", root),
            patch.object(secureboot, "_SECURE_BOOT_VAR", root / "SecureBoot"),
        ):
            self.assertEqual(manager.current_state(), UNAVAILABLE)

    def test_current_state_reads_the_machine(self):
        manager, _calls = self.manager(installed={PACKAGE})
        root = _temporary_dir(self)
        variable = root / "SecureBoot"
        variable.write_bytes(b"\x06\x00\x00\x00\x01")
        record = root / "status.json"
        record.write_text(
            '{"loaders":"yes","boot_entry":"yes","signed_kernel":"yes","key":"enrolled"}',
            encoding="utf-8",
        )
        unit = root / "big-secureboot-status.service"
        unit.touch()
        record.chmod(0o644)
        root.chmod(0o755)
        with (
            patch.object(secureboot, "_RECORD_OWNER", os.getuid()),
            patch.object(secureboot, "_EFI_DIR", root),
            patch.object(secureboot, "_SECURE_BOOT_VAR", variable),
            patch.object(secureboot, "_RECORD", record),
            patch.object(secureboot, "_RECORDING_UNIT", unit),
        ):
            self.assertEqual(manager.current_state(), ACTIVE)
            variable.write_bytes(b"\x06\x00\x00\x00\x00")
            self.assertEqual(manager.current_state(), SB_OFF)
            record.write_text("not json", encoding="utf-8")
            self.assertEqual(manager.current_state(), FAILED)
            record.write_text('["not", "a", "record"]', encoding="utf-8")
            self.assertEqual(manager.current_state(), FAILED)
            unit.unlink()
            self.assertEqual(manager.current_state(), UNREPORTED)
        with patch.object(secureboot, "_EFI_DIR", root / "missing"):
            self.assertEqual(manager.current_state(), UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()
