"""Regression tests for shell notification scripts."""

import contextlib
import getpass
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
UDEV_SCRIPT = REPO_ROOT / "usr/share/big-driver-manager/udev-notify.sh"
LOGIN_SCRIPT = REPO_ROOT / "usr/share/big-driver-manager/login-check-drivers.sh"
TEST_DIALOG_SCRIPT = REPO_ROOT / "usr/share/big-driver-manager/test-udev-dialog.sh"


class ScriptTestCase(unittest.TestCase):
    """Common helpers for running shell scripts with fake binaries."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.base = Path(self.tmpdir.name)
        self.fakebin = self.base / "fakebin"
        self.fakebin.mkdir()
        self.runtime_dir = self.base / "runtime"
        self.dialog_log = self.base / "dialog.log"
        self.systemd_run_log = self.base / "systemd-run.log"
        self.user = getpass.getuser()

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_executable(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def _write_fake_bin(self, name: str, content: str) -> None:
        self._write_executable(self.fakebin / name, content)

    def _write_dialog_script(self) -> Path:
        path = self.base / "dialog.py"
        path.write_text(
            textwrap.dedent(
                """
                import os
                import pathlib
                import sys

                log_path = pathlib.Path(os.environ["BDM_DIALOG_LOG"])
                with log_path.open("a", encoding="utf-8") as handle:
                    handle.write(" ".join(sys.argv[1:]) + "\\n")
                """
            ),
            encoding="utf-8",
        )
        return path

    def _script_env(self, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.fakebin}:{env['PATH']}"
        env["USER"] = self.user
        env["BDM_DIALOG_LOG"] = str(self.dialog_log)
        env["BDM_DIALOG_DELAY"] = "0"
        env.update(extra)
        return env


class TestUdevNotifyScript(ScriptTestCase):
    """Tests for udev-notify.sh security and cooldown behavior."""

    def setUp(self):
        super().setUp()
        self.cache_file = self.base / "ids_cache.txt"
        self.cache_file.write_text(
            "1234:5678\tdevice-ids\ttest-driver\ttest-package\tTest driver\n",
            encoding="utf-8",
        )
        self.dialog_script = self._write_dialog_script()
        self._write_fake_bin(
            "pacman",
            "#!/bin/sh\nexit 1\n",
        )
        self._write_fake_bin(
            "loginctl",
            textwrap.dedent(
                f"""\
                #!/bin/sh
                if [ "$1" = "list-sessions" ]; then
                    printf '10 seat0\\n'
                    exit 0
                fi
                if [ "$1" = "show-session" ]; then
                    case "$4" in
                        Name) printf '%s\\n' '{self.user}' ;;
                        Type) printf 'wayland\\n' ;;
                        State) printf '%s\\n' "${{FAKE_STATE:-active}}" ;;
                        Class) printf '%s\\n' "${{FAKE_CLASS:-user}}" ;;
                    esac
                    exit 0
                fi
                exit 1
                """
            ),
        )
        self._write_fake_bin(
            "systemd-run",
            textwrap.dedent(
                """\
                #!/bin/sh
                printf '%s\n' "$*" >> "$BDM_SYSTEMD_RUN_LOG"
                exit 0
                """
            ),
        )

    def test_runtime_dir_and_cooldown_are_enforced(self):
        env = self._script_env(
            BDM_CACHE_FILE=str(self.cache_file),
            BDM_DIALOG_SCRIPT=str(self.dialog_script),
            BDM_RUNTIME_DIR=str(self.runtime_dir),
            BDM_SYSTEMD_RUN_LOG=str(self.systemd_run_log),
            BDM_PACMAN_BIN=str(self.fakebin / "pacman"),
            BDM_LOGINCTL_BIN=str(self.fakebin / "loginctl"),
            BDM_SYSTEMD_RUN_BIN=str(self.fakebin / "systemd-run"),
            BDM_PYTHON_BIN=sys.executable,
        )

        subprocess.run(
            ["bash", str(UDEV_SCRIPT), "usb", "1234", "5678"],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )
        subprocess.run(
            ["bash", str(UDEV_SCRIPT), "usb", "1234", "5678"],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )

        self.assertTrue((self.runtime_dir / "notify-state").is_dir())
        log_lines = self.systemd_run_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log_lines), 1)
        self.assertIn(str(self.dialog_script), log_lines[0])
        # Only the user's manager has the session's display.
        self.assertIn(f"--user --machine={self.user}@.host", log_lines[0])

    def _udev_env(self, **extra):
        values = {
            "BDM_CACHE_FILE": str(self.cache_file),
            "BDM_DIALOG_SCRIPT": str(self.dialog_script),
            "BDM_RUNTIME_DIR": str(self.runtime_dir),
            "BDM_SYSTEMD_RUN_LOG": str(self.systemd_run_log),
            "BDM_PACMAN_BIN": str(self.fakebin / "pacman"),
            "BDM_LOGINCTL_BIN": str(self.fakebin / "loginctl"),
            "BDM_SYSTEMD_RUN_BIN": str(self.fakebin / "systemd-run"),
            "BDM_PYTHON_BIN": sys.executable,
            "BDM_DRIVER_WAIT": "1",
        }
        return self._script_env(**{**values, **extra})

    def _fake_usb_device(self, driver: str | None) -> tuple[Path, str]:
        """Create <root>/devices/usb2/2-2.3 with one interface (optionally bound)."""
        root = self.base / "sys"
        dev = root / "devices" / "usb2" / "2-2.3"
        intf = dev / "2-2.3:1.0"
        intf.mkdir(parents=True)
        if driver:
            drv = root / "bus" / "usb" / "drivers" / driver
            drv.mkdir(parents=True)
            (intf / "driver").symlink_to(drv)
        return root, "/devices/usb2/2-2.3"

    def test_device_with_kernel_driver_is_silent(self):
        """RTL8153 case: r8152 already bound -> no third-party suggestion."""
        root, devpath = self._fake_usb_device("r8152")
        env = self._udev_env(BDM_SYSFS_ROOT=str(root))
        subprocess.run(
            ["bash", str(UDEV_SCRIPT), "usb", "1234", "5678", devpath],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )
        self.assertFalse(self.systemd_run_log.exists())

    def _notify(self, vendor="1234", device="5678", **extra) -> int:
        subprocess.run(
            ["bash", str(UDEV_SCRIPT), "usb", vendor, device],
            check=True,
            env=self._udev_env(**extra),
            cwd=REPO_ROOT,
        )
        if not self.systemd_run_log.exists():
            return 0
        return len(self.systemd_run_log.read_text(encoding="utf-8").splitlines())

    def test_only_active_person_notified(self):
        # A device seen at the login screen is still offered once a person
        # logs in: no cooldown starts without a dialog.
        for extra in ({"FAKE_CLASS": "greeter"}, {"FAKE_STATE": "online"}):
            with self.subTest(extra=extra):
                self.assertEqual(self._notify(**extra), 0)
        self.assertEqual(self._notify(), 1)

    def test_installed_package_skipped(self):
        self._write_fake_bin("pacman", "#!/bin/sh\nexit 0\n")
        self.assertEqual(self._notify(), 0)

    def test_all_in_one_with_its_printer_installed_offers_the_scanner(self):
        self.cache_file.write_text(
            "1234:5678\tprinter\ta\tpa\tA\n"
            "1234:5678\tprinter\tb\tpb\tB\n"
            "1234:5678\tscanner\tc\tpc\tC\n",
            encoding="utf-8",
        )
        self._write_fake_bin("pacman", '#!/bin/sh\n[ "$2" = pb ]\n')
        # The printer's notice, just shown, does not hold the scanner's back.
        self._write_fake_bin("pacman", "#!/bin/sh\nexit 1\n")
        self.assertEqual(self._notify(), 1)
        self._write_fake_bin("pacman", '#!/bin/sh\n[ "$2" = pb ]\n')
        self.assertEqual(self._notify(), 2)
        self.assertTrue(self.systemd_run_log.read_text().endswith("scanner c pc C\n"))

    def test_only_the_device_id_column_matches(self):
        self.cache_file.write_text(
            "ABCD:0001\tdevice-ids\tother\tother-package\tAlso for 1234:5678\n",
            encoding="utf-8",
        )
        self.assertEqual(self._notify(), 0)

    def test_a_burst_of_devices_is_capped(self):
        self.cache_file.write_text(
            "".join(
                f"1234:000{n}\tdevice-ids\td{n}\tp{n}\tDriver {n}\n" for n in range(3)
            ),
            encoding="utf-8",
        )
        for n in range(3):
            count = self._notify(device=f"000{n}", BDM_MAX_CONCURRENT="2")
        self.assertEqual(count, 2)

    def test_device_without_driver_still_notifies(self):
        # usbhid takes a wheel as any input device, without its force feedback.
        root, devpath = self._fake_usb_device("usbhid")
        env = self._udev_env(BDM_SYSFS_ROOT=str(root))
        subprocess.run(
            ["bash", str(UDEV_SCRIPT), "usb", "1234", "5678", devpath],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )
        self.assertEqual(
            len(self.systemd_run_log.read_text(encoding="utf-8").splitlines()), 1
        )


class TestLoginCheckScript(ScriptTestCase):
    """Tests for login-check-drivers.sh session gating and blacklist logic."""

    def setUp(self):
        super().setUp()
        self.cache_file = self.base / "ids_cache.txt"
        self.cache_file.write_text(
            "1234:5678\tdevice-ids\ttest-driver\ttest-package\tTest driver\n",
            encoding="utf-8",
        )
        self.fw_cache_file = self.base / "firmware_cache.txt"
        self.fw_cache_file.write_text("", encoding="utf-8")
        self.dialog_script = self._write_dialog_script()
        self.blacklist_file = self.base / "ignored_devices.json"
        self.shown_file = self.base / "shown"
        self._write_fake_bin(
            "pacman",
            "#!/bin/sh\nexit 1\n",
        )
        self._write_fake_bin(
            "lspci",
            "#!/bin/sh\nprintf '00:02.0 0300: 1234:5678 (rev 01)\\n'\n",
        )
        self._write_fake_bin(
            "dmesg",
            "#!/bin/sh\nexit 0\n",
        )

    def test_blacklist_prevents_dialog(self):
        self.blacklist_file.write_text(json.dumps(["1234:5678"]), encoding="utf-8")
        env = self._script_env(
            BDM_CACHE_FILE=str(self.cache_file),
            BDM_DIALOG_SCRIPT=str(self.dialog_script),
            BDM_BLACKLIST_FILE=str(self.blacklist_file),
            BDM_SHOWN_FILE=str(self.shown_file),
            BDM_FW_CACHE_FILE=str(self.fw_cache_file),
            BDM_MAX_DIALOGS="1",
            BDM_PACMAN_BIN=str(self.fakebin / "pacman"),
            BDM_LSPCI_BIN=str(self.fakebin / "lspci"),
            BDM_DMESG_BIN=str(self.fakebin / "dmesg"),
            BDM_PYTHON_BIN=sys.executable,
        )

        subprocess.run(
            ["bash", str(LOGIN_SCRIPT)],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )
        time.sleep(0.2)

        self.assertFalse(self.dialog_log.exists())

    def _check(self, **extra) -> list[str]:
        env = self._script_env(
            BDM_CACHE_FILE=str(self.cache_file),
            BDM_DIALOG_SCRIPT=str(self.dialog_script),
            BDM_BLACKLIST_FILE=str(self.blacklist_file),
            BDM_SHOWN_FILE=str(self.shown_file),
            BDM_FW_CACHE_FILE=str(self.fw_cache_file),
            BDM_PACMAN_BIN=str(self.fakebin / "pacman"),
            BDM_LSPCI_BIN=str(self.fakebin / "lspci"),
            BDM_DMESG_BIN=str(self.fakebin / "dmesg"),
            BDM_PYTHON_BIN=sys.executable,
            **extra,
        )
        subprocess.run(["bash", str(LOGIN_SCRIPT)], check=True, env=env, cwd=REPO_ROOT)
        time.sleep(0.3)
        if not self.dialog_log.exists():
            return []
        return self.dialog_log.read_text(encoding="utf-8").splitlines()

    def test_all_in_one_with_its_printer_installed_offers_the_scanner(self):
        self.cache_file.write_text(
            "1234:5678\tprinter\ta\tpa\tA\n"
            "1234:5678\tprinter\tb\tpb\tB\n"
            "1234:5678\tscanner\tc\tpc\tC\n",
            encoding="utf-8",
        )
        self._write_fake_bin("pacman", '#!/bin/sh\n[ "$2" = pb ]\n')
        shown = self._check()
        self.assertEqual(len(shown), 1)
        self.assertIn("scanner", shown[0])

    def test_ignored_firmware_skipped(self):
        self._write_fake_bin(
            "dmesg",
            "#!/bin/sh\necho 'Direct firmware load for vendor/fw.bin failed with error -2'\n",
        )
        self.cache_file.write_text("", encoding="utf-8")
        self.fw_cache_file.write_text("vendor/fw.bin\tfw-package\tFirmware\n")
        self.blacklist_file.write_text(json.dumps(["fw:fw-package"]), encoding="utf-8")
        self.assertEqual(self._check(), [])
        self.blacklist_file.write_text("[]", encoding="utf-8")
        self.shown_file.unlink(missing_ok=True)
        self.assertEqual(len(self._check()), 1)

    def test_device_told_about_on_plugging_in_not_repeated(self):
        state = self.base / "notify-state"
        state.mkdir()
        told = state / "1234_5678_device-ids"
        told.write_text(f"{self.user}\n", encoding="utf-8")
        self.assertEqual(self._check(BDM_NOTIFY_STATE=str(state)), [])
        os.utime(told, (0, 0))
        self.assertEqual(len(self._check(BDM_NOTIFY_STATE=str(state))), 1)
        # Another person's notice, however recent, was not this one's.
        self.shown_file.unlink()
        told.write_text(f"not-{self.user}\n", encoding="utf-8")
        self.assertEqual(len(self._check(BDM_NOTIFY_STATE=str(state))), 2)

    def test_nothing_shown_holds_nothing_back(self):
        self.cache_file.write_text("", encoding="utf-8")
        self.assertEqual(self._check(), [])
        self.assertFalse(self.shown_file.exists())

    def test_no_more_dialogs_than_the_limit(self):
        self._write_fake_bin(
            "lspci",
            "#!/bin/sh\nprintf '00:02.0 0300: 1234:5678\\n00:03.0 0200: 1234:9999\\n'\n",
        )
        self.cache_file.write_text(
            "1234:5678\tdevice-ids\ta\tpa\tA\n1234:9999\tdevice-ids\tb\tpb\tB\n"
        )
        self.assertEqual(len(self._check(BDM_MAX_DIALOGS="1")), 1)

    def test_built_in_driver_skips_only_the_driver_rows(self):
        self._write_fake_bin(
            "lspci",
            "#!/bin/sh\n"
            "printf '00:02.0 0300: 1234:5678\\n\\tKernel driver in use: usblp\\n'\n",
        )
        self.cache_file.write_text(
            "1234:5678\tdevice-ids\ta\tpa\tA\n1234:5678\tprinter\tb\tpb\tB\n"
        )
        self.assertEqual(self._check(), ["pci 1234 5678 printer b pb B"])

    def test_generic_usb_driver_does_not_count(self):
        self._write_fake_bin("lspci", "#!/bin/sh\nexit 0\n")
        sysfs = self.base / "usb"
        for driver, offered in (("usbhid", 1), ("r8152", 0)):
            with self.subTest(driver=driver):
                shutil.rmtree(sysfs, ignore_errors=True)
                interface = sysfs / "1-1" / "1-1:1.0"
                interface.mkdir(parents=True)
                (sysfs / "1-1" / "idVendor").write_text("1234\n")
                (sysfs / "1-1" / "idProduct").write_text("5678\n")
                (self.base / driver).mkdir()
                (interface / "driver").symlink_to(self.base / driver)
                self.shown_file.unlink(missing_ok=True)
                self.dialog_log.unlink(missing_ok=True)
                self.assertEqual(len(self._check(BDM_USB_SYSFS=str(sysfs))), offered)

    def test_waits_for_its_dialogs(self):
        """The unit's cgroup dies with the script: a dialog still open then
        would be killed."""
        self.dialog_script.write_text(
            textwrap.dedent(
                """
                import os
                import pathlib
                import time

                time.sleep(4)
                shown = pathlib.Path(os.environ["BDM_SHOWN_FILE"]).exists()
                log = pathlib.Path(os.environ["BDM_DIALOG_LOG"])
                log.write_text(f"answered, shown file: {shown}\\n")
                """
            ),
            encoding="utf-8",
        )
        self.assertEqual(self._check(), ["answered, shown file: True"])

    def test_one_dialog_for_each_device(self):
        """Several packages serve one device: the first is offered, none when
        any of them is installed."""
        self._write_fake_bin(
            "lspci",
            "#!/bin/sh\nprintf '00:02.0 0300: 1234:5678\\n00:03.0 0200: 1234:9999\\n'\n",
        )
        self.cache_file.write_text(
            "1234:5678\tdevice-ids\ta\tpa\tA\n"
            "1234:9999\tdevice-ids\tc\tpc\tC\n"
            "1234:5678\tdevice-ids\tb\tpb\tB\n"
        )
        offered_a = "pci 1234 5678 device-ids a pa A"
        offered_c = "pci 1234 9999 device-ids c pc C"
        for installed, offered in (
            ("none", [offered_a, offered_c]),
            ("pa", [offered_c]),
            ("pb", [offered_c]),
        ):
            with self.subTest(installed=installed):
                self._write_fake_bin("pacman", f'#!/bin/sh\n[ "$2" = {installed} ]\n')
                self.shown_file.unlink(missing_ok=True)
                self.dialog_log.unlink(missing_ok=True)
                self.assertEqual(sorted(self._check()), offered)

    def test_shown_file_blocks_repeat_dialogs(self):
        env = self._script_env(
            BDM_CACHE_FILE=str(self.cache_file),
            BDM_DIALOG_SCRIPT=str(self.dialog_script),
            BDM_BLACKLIST_FILE=str(self.blacklist_file),
            BDM_SHOWN_FILE=str(self.shown_file),
            BDM_FW_CACHE_FILE=str(self.fw_cache_file),
            BDM_MAX_DIALOGS="1",
            BDM_PACMAN_BIN=str(self.fakebin / "pacman"),
            BDM_LSPCI_BIN=str(self.fakebin / "lspci"),
            BDM_DMESG_BIN=str(self.fakebin / "dmesg"),
            BDM_PYTHON_BIN=sys.executable,
        )

        subprocess.run(
            ["bash", str(LOGIN_SCRIPT)],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )
        time.sleep(0.3)
        subprocess.run(
            ["bash", str(LOGIN_SCRIPT)],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )
        time.sleep(0.3)

        lines = self.dialog_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(self.shown_file.exists())


class TestDialogTestScript(ScriptTestCase):
    """Tests for test-udev-dialog.sh device simulation helper."""

    def setUp(self):
        super().setUp()
        self.dialog_script = self._write_dialog_script()
        self.assets_dir = self.base / "assets"
        driver_dir = self.assets_dir / "device-ids" / "test-usb-driver"
        driver_dir.mkdir(parents=True)
        (driver_dir / "usb.ids").write_text("1234:5678\n", encoding="utf-8")
        (driver_dir / "pkg").write_text("test-package\n", encoding="utf-8")
        (driver_dir / "description").write_text("Test USB Driver\n", encoding="utf-8")
        firmware_dir = self.assets_dir / "firmware" / "test-firmware-package"
        firmware_dir.mkdir(parents=True)
        (firmware_dir / "description").write_text(
            "Test Firmware Package\n", encoding="utf-8"
        )

    def test_resolves_device_from_assets_and_launches_dialog(self):
        env = self._script_env(
            BDM_ASSETS_DIR=str(self.assets_dir),
            BDM_CACHE_FILE=str(self.base / "missing-cache.txt"),
            BDM_DIALOG_SCRIPT=str(self.dialog_script),
            BDM_PYTHON_BIN=sys.executable,
        )

        subprocess.run(
            ["bash", str(TEST_DIALOG_SCRIPT), "usb", "0x1234", "0x5678"],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )

        logged = self.dialog_log.read_text(encoding="utf-8").strip()
        self.assertEqual(
            logged,
            "usb 1234 5678 device-ids test-usb-driver test-package Test USB Driver",
        )

    def test_resolves_firmware_package_from_assets_and_launches_dialog(self):
        env = self._script_env(
            BDM_ASSETS_DIR=str(self.assets_dir),
            BDM_CACHE_FILE=str(self.base / "missing-cache.txt"),
            BDM_FW_CACHE_FILE=str(self.base / "missing-firmware-cache.txt"),
            BDM_DIALOG_SCRIPT=str(self.dialog_script),
            BDM_PYTHON_BIN=sys.executable,
        )

        subprocess.run(
            ["bash", str(TEST_DIALOG_SCRIPT), "firmware", "test-firmware-package"],
            check=True,
            env=env,
            cwd=REPO_ROOT,
        )

        logged = self.dialog_log.read_text(encoding="utf-8").strip()
        self.assertEqual(
            logged,
            "firmware 0000 0000 firmware test-firmware-package test-firmware-package Test Firmware Package",
        )


class TestDriverDialog(unittest.TestCase):
    def test_hotplug_honours_the_ignore_list(self):
        import importlib.util
        from unittest.mock import patch

        path = REPO_ROOT / "usr/share/big-driver-manager/udev-driver-dialog.py"
        spec = importlib.util.spec_from_file_location("udev_driver_dialog", path)
        dialog = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dialog)
        argv = ["dialog", "usb", "1234", "abcd", "device-ids", "drv", "pkg", "Driver"]
        with tempfile.TemporaryDirectory() as config:
            ignored = Path(config) / "big-driver-manager" / "ignored_devices.json"
            ignored.parent.mkdir()
            # A hand-edited list holding a non-string is refused, never fatal.
            for entries, shown in ((["1234:ABCD"], False), ([], True), ([1], True)):
                ignored.write_text(json.dumps(entries), encoding="utf-8")
                with (
                    self.subTest(entries=entries),
                    patch.dict(os.environ, {"XDG_CONFIG_HOME": config}),
                    patch.object(sys, "argv", argv),
                    patch.object(dialog, "DriverDialog") as window,
                    self.assertRaises(SystemExit)
                    if not shown
                    else contextlib.nullcontext(),
                ):
                    dialog.main()
                self.assertEqual(window.called, shown)


if __name__ == "__main__":
    unittest.main()
