"""Additional unit coverage for core and logging modules."""

from __future__ import annotations

import logging
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(
    0,
    os.path.join(
        os.path.dirname(__file__), "..", "usr", "share", "big-driver-manager-cli"
    ),
)


class TestNetworkPrinters(unittest.TestCase):
    def test_unbranded_printer_names_no_other(self):
        from core.driver_database import PeripheralEntry
        from core.hardware_detect import NetworkPrinter, match_network_printers

        db = SimpleNamespace(
            printers=[
                PeripheralEntry(name="b", description="", package="brother-hl1210w")
            ]
        )
        found = [
            NetworkPrinter("Office", "", "LaserJet 9000", "192.168.1.99", "_ipp._tcp"),
            NetworkPrinter("HL", "Brother", "HL-1210W", "192.168.1.5", "_ipp._tcp"),
        ]
        match_network_printers(db, found)
        self.assertEqual(db.printers[0].detected_device_name, "HL-1210W (192.168.1.5)")

    def test_only_the_driver_of_its_model_names_a_network_printer(self):
        from core.driver_database import PeripheralEntry
        from core.hardware_detect import NetworkPrinter, match_network_printers

        db = SimpleNamespace(
            printers=[
                PeripheralEntry(name, "", name)
                for name in (
                    "brother-mfc-l2700dw",
                    "brother-hl1210w",
                    "brother-hll1210",
                )
            ]
        )
        found = [
            NetworkPrinter("A", "Brother", "HL-1210W series", "10.0.0.5", "_ipp._tcp"),
            NetworkPrinter("B", "Brother", "MFC-L2700DW", "10.0.0.6", "_ipp._tcp"),
        ]
        self.assertEqual(match_network_printers(db, found), 3)
        self.assertEqual(
            [p.detected_device_name for p in db.printers],
            ["MFC-L2700DW (10.0.0.6)", "HL-1210W series (10.0.0.5)", None],
        )

    def test_printer_without_manufacturer_detects_nothing(self):
        # No manufacturer is no match: "" is in every package name.
        from core.driver_database import PeripheralEntry
        from core.hardware_detect import NetworkPrinter, match_network_printers

        db = SimpleNamespace(
            printers=[PeripheralEntry(name="b", description="", package="brother-x")]
        )
        found = [NetworkPrinter("", "", "", "192.168.1.99", "_ipp._tcp")]
        self.assertEqual(match_network_printers(db, found), 0)
        self.assertFalse(db.printers[0].detected)

    def test_unknown_manufacturer_matches_whole_words(self):
        from core.driver_database import PeripheralEntry
        from core.hardware_detect import NetworkPrinter, match_network_printers

        for manufacturer, matched in (
            ("e", []),
            ("er", []),
            ("Savin", ["ppds-savin"]),
            # Brands of the table also reach packages named after their tools.
            ("Hp", ["hplip-plugin"]),
            ("Dell", ["dell2150-cups"]),
            ("Canon", ["cnijfilter2-mg3600"]),
        ):
            packages = (
                "hplip-plugin",
                "dell2150-cups",
                "ppds-savin",
                "cnijfilter2-mg3600",
            )
            database = SimpleNamespace(
                printers=[PeripheralEntry(name, "", name) for name in packages]
            )
            found = [NetworkPrinter("P", manufacturer, "M", "10.0.0.5", "_ipp._tcp")]
            count = match_network_printers(database, found)
            with self.subTest(manufacturer=manufacturer):
                self.assertEqual(
                    [p.package for p in database.printers if p.detected], matched
                )
                self.assertEqual(count, len(matched))

    def test_announced_manufacturers_reach_their_packages(self):
        from core.hardware_detect import _parse_avahi_output

        output = "".join(
            f'=;eth0;IPv4;P{i};_ipp._tcp;local;h{i}.local;10.0.0.{i};631;"usb_MFG={mfg}" "ty=M"\n'
            for i, mfg in enumerate(
                ("Hewlett-Packard", "KONICA MINOLTA", "FUJI XEROX", "Acme", "HPRT")
            )
        )
        printers = _parse_avahi_output(output, "_ipp._tcp")
        # HPRT is a brand of its own, not HP.
        self.assertEqual(
            [p.manufacturer for p in printers],
            ["Hp", "Konica", "Fuji", "Acme", "HPRT"],
        )

    def test_printer_name_gives_manufacturer(self):
        from core.hardware_detect import _parse_avahi_output

        output = "".join(
            f'=;eth0;IPv4;{name};_ipp._tcp;local;h{i}.local;10.0.0.{i};631;"ty=M"\n'
            for i, name in enumerate(("Canon_MF640", "HP-LaserJet", "HPRT_N41"))
        )
        printers = _parse_avahi_output(output, "_ipp._tcp")
        self.assertEqual([p.manufacturer for p in printers], ["Canon", "Hp", ""])

    def test_escaped_bytes_are_utf8_text(self):
        # Escapes as libavahi-common 0.9 writes them.
        from core.hardware_detect import _decode_avahi_escapes

        for escaped, text in (
            (
                "Impress\\195\\163o\\032S\\195\\163o\\.Paulo\\\\x\\059q",
                "Impressão São.Paulo\\x;q",
            ),
            ("\\230\\151\\165\\230\\156\\172\\0321_2-3", "日本 1_2-3"),
            ("\\195\\16965", "é65"),
            ("\\\\065", "\\065"),
            ("raw é", "raw é"),
            ("a\\000\\001\\010\\127\\194\\133b", "ab"),
            ("a\\233b", "a\ufffdb"),
            # Line separators and direction overrides go, joiners stay.
            ("a\u2028\u2029\u202e\u2066\u200f\u061cb", "ab"),
            ("\\226\\128\\174x", "x"),
            ("\u0646\u200c\u0645 \u200d", "\u0646\u200c\u0645 \u200d"),
            ("a\\999b\\", "a999b\\"),
        ):
            with self.subTest(escaped=escaped):
                self.assertEqual(_decode_avahi_escapes(escaped), text)

    def test_txt_record_keeps_separators_and_quotes(self):
        from core.hardware_detect import _parse_avahi_output

        output = (
            "=;eth0;IPv4;P;_ipp._tcp;local;h.local;10.0.0.7;631;"
            '"note=2nd floor; left" "usb_MFG=Canon" '
            '"usb_MDL=MF \\"640\\"\\000 \\195\\169"\n'
        )
        (printer,) = _parse_avahi_output(output, "_ipp._tcp")
        self.assertEqual(printer.manufacturer, "Canon")
        self.assertEqual(printer.model, 'MF "640" é')

    def test_undecodable_answer_keeps_other_printers(self):
        from core import hardware_detect

        answer = (
            b'=;eth0;IPv4;A;_ipp._tcp;local;a.local;10.0.0.7;631;"ty=\xe9"\n'
            b'=;eth0;IPv4;B;_ipp._tcp;local;b.local;10.0.0.8;631;"ty=X"\n'
        )
        with TemporaryDirectory() as directory:
            recorded = Path(directory) / "answer"
            recorded.write_bytes(answer)
            output = hardware_detect._run(["cat", str(recorded)])
        printers = hardware_detect._parse_avahi_output(output, "_ipp._tcp")
        self.assertEqual([p.ip for p in printers], ["10.0.0.7", "10.0.0.8"])

    def test_blank_name_keeps_scanning(self):
        from core.hardware_detect import _parse_avahi_output

        output = (
            '=;eth0;IPv4;\\032;_ipp._tcp;local;h.local;10.0.0.7;631;"ty=X"\n'
            '=;eth0;IPv4;Epson L3150;_ipp._tcp;local;e.local;10.0.0.8;631;"ty=L3150"\n'
        )
        printers = _parse_avahi_output(output, "_ipp._tcp")
        self.assertEqual([p.ip for p in printers], ["10.0.0.7", "10.0.0.8"])


class TestUnpluggedDevices(unittest.TestCase):
    def test_unplugged_device_is_forgotten(self):
        from core.driver_database import DriverModule
        from core.hardware_detect import DetectedDevice, match_modules

        module = DriverModule("m", "wifi", "", "pkg", usb_ids=[("0BDA", "8178")])
        database = SimpleNamespace(modules=[module])
        device = DetectedDevice(
            "usb", "0BDA", "8178", "RTL8192CU", driver_in_use="rtl8192cu"
        )
        match_modules(database, [device], installed_cache=set())
        self.assertTrue(module.detected)
        self.assertEqual(match_modules(database, [], installed_cache=set()), [])
        self.assertEqual(
            module, DriverModule("m", "wifi", "", "pkg", usb_ids=[("0BDA", "8178")])
        )

    def test_working_device_does_not_hide_one_without_driver(self):
        from core.driver_database import DriverModule
        from core.hardware_detect import DetectedDevice, match_modules

        ids = [("0BDA", "8178"), ("0BDA", "8179")]
        module = DriverModule("m", "wifi", "", "pkg", usb_ids=ids)
        works = DetectedDevice("usb", *ids[0], "works", driver_in_use="rtl8192cu")
        idle = DetectedDevice("usb", *ids[1], "idle")
        match_modules(
            SimpleNamespace(modules=[module]), [works, idle], installed_cache=set()
        )
        self.assertEqual(module.detected_device_name, "idle")
        self.assertFalse(module.device_has_driver)

    def test_absent_network_printer_is_forgotten(self):
        from core import hardware_detect
        from core.driver_database import PeripheralEntry

        printer = PeripheralEntry("brother-x", "", "brother-x")
        database = SimpleNamespace(printers=[printer], scanners=[])
        found = [
            hardware_detect.NetworkPrinter(
                "HL", "Brother", "HL-1210W", "192.168.1.5", "_ipp._tcp"
            )
        ]
        hardware_detect.match_network_printers(database, found)
        self.assertTrue(printer.detected)
        with patch.object(hardware_detect, "detect_usb_devices", return_value=[]):
            hardware_detect.update_peripheral_install_status(database, set())
        self.assertFalse(printer.detected)
        self.assertIsNone(printer.detected_device_name)

    def test_failed_usb_query_keeps_the_installed_drivers(self):
        from core import hardware_detect
        from core.driver_database import PeripheralEntry

        printer = PeripheralEntry("brother-x", "", "brother-x")
        scanner = PeripheralEntry("iscan", "", "iscan")
        printer.detected = scanner.detected = True
        printer.detected_device_name = "Brother HL-1210W"
        database = SimpleNamespace(printers=[printer], scanners=[scanner])
        failure = hardware_detect.CommandError("lsusb")
        with (
            patch.object(hardware_detect, "detect_usb_devices", side_effect=failure),
            self.assertRaises(hardware_detect.CommandError),
        ):
            hardware_detect.update_peripheral_install_status(
                database, {"brother-x", "iscan"}
            )
        for entry in (printer, scanner):
            self.assertTrue(entry.installed)
            self.assertFalse(entry.detected)
            self.assertIsNone(entry.detected_device_name)


class TestBaseManagerExtra(unittest.TestCase):
    def test_cli_request_uses_the_launcher(self):
        captured = []

        def launcher(target, args):
            captured.append((target.__name__, args))

        from core import base_manager, privileged

        mgr = base_manager.BaseManager(thread_launcher=launcher)
        with patch.object(privileged, "is_root", return_value=False):
            mgr.run_cli_command(["gpu", "configure"], None, None, None, "Setup")

        self.assertEqual(captured[0][0], "_run_command")
        self.assertEqual(
            captured[0][1][0], ["pkexec", privileged.CLI_BIN, "gpu", "configure"]
        )
        self.assertEqual(captured[0][1][-1], "Setup")

    def _pamac(self, returncode=0, found="/usr/bin/pamac-installer", **request):
        from core import base_manager

        mgr = base_manager.BaseManager(
            thread_launcher=lambda target, args: target(*args)
        )
        statuses, completed = [], []
        with (
            patch.object(base_manager.shutil, "which", return_value=found),
            patch.object(base_manager, "_PACMAN_LOCAL_DB", os.path.dirname(__file__)),
            patch.object(base_manager.subprocess, "run") as run,
        ):
            run.return_value.returncode = returncode
            mgr.run_pamac_installer(
                status_callback=statuses.append,
                complete_callback=completed.append,
                **request,
            )
        return mgr, run, statuses, completed

    def test_a_failed_transaction_says_whether_packages_changed(self):
        from core import base_manager

        for touched, wanted in ((False, "did not apply"), (True, "a later step")):
            with (
                self.subTest(touched=touched),
                TemporaryDirectory() as local,
                patch.object(base_manager, "_PACMAN_LOCAL_DB", local),
            ):
                os.utime(local, ns=(1, 1))
                mgr = base_manager.BaseManager(
                    thread_launcher=lambda target, args: target(*args)
                )

                def pamac(*_args, local=local, touched=touched, **_kwargs):
                    if touched:
                        os.mkdir(os.path.join(local, "r8101-dkms-1.035.03-2"))
                    return SimpleNamespace(returncode=1)

                with (
                    patch.object(base_manager.shutil, "which", return_value="/p"),
                    patch.object(base_manager.subprocess, "run", pamac),
                ):
                    mgr.run_pamac_installer(build=["r8101-dkms"])
                self.assertIn(wanted, mgr.last_error_hint)

    def test_pamac_installer_gets_the_whole_transaction(self):
        _mgr, run, statuses, completed = self._pamac(
            install=["linux612", "linux612-headers"], remove=["linux66"], build=["x"]
        )
        self.assertEqual(
            run.call_args.args[0],
            [
                "/usr/bin/pamac-installer",
                "linux612",
                "linux612-headers",
                "--remove",
                "linux66",
                "--build",
                "x",
            ],
        )
        self.assertNotIn("--no-confirm", run.call_args.args[0])
        self.assertEqual(completed, [True])
        self.assertTrue(statuses)

    def test_unapplied_transaction_fails_with_cause(self):
        mgr, _run, _statuses, completed = self._pamac(1, remove=["r8168"])
        self.assertEqual(completed, [False])
        self.assertIn("Pamac", mgr.last_error_hint)

    def test_option_like_name_never_reaches_pamac(self):
        _mgr, run, _statuses, completed = self._pamac(install=["--no-confirm"])
        run.assert_not_called()
        self.assertEqual(completed, [False])

    def test_without_pamac_installer_nothing_runs(self):
        mgr, run, _statuses, completed = self._pamac(found=None, install=["x"])
        run.assert_not_called()
        self.assertEqual(completed, [False])
        self.assertIn("pamac-installer", mgr.last_error_hint)

    def test_run_command_retries_on_locked_database(self):
        from core.base_manager import BaseManager

        mgr = BaseManager()
        outputs = []
        completed = []

        def fake_attempt(_cmd, attempt, _status, _output, _op):
            if attempt == 0:
                mgr._last_output_lines = ["error: unable to lock database"]
                return 1
            return 0

        with (
            patch.object(mgr, "_run_single_attempt", side_effect=fake_attempt),
            patch("core.base_manager.time.sleep") as sleep_mock,
        ):
            mgr._run_command(
                ["pkexec", "big-driver-manager-cli", "gpu", "install"],
                None,
                outputs.append,
                completed.append,
                "Installing pkg",
            )

        self.assertGreaterEqual(len(outputs), 3)
        self.assertEqual(completed, [True])
        sleep_mock.assert_called_once()

    def test_run_single_attempt_handles_spawn_exception(self):
        from core.base_manager import BaseManager

        mgr = BaseManager()
        outputs = []
        statuses = []

        with patch("core.base_manager.subprocess.Popen", side_effect=OSError("boom")):
            result = mgr._run_single_attempt(
                ["pkexec", "big-driver-manager-cli"],
                0,
                statuses.append,
                outputs.append,
                "Install",
            )

        self.assertIsNone(result)
        self.assertTrue(any("boom" in line for line in outputs))
        self.assertTrue(any("boom" in text for text in statuses))

    def test_status_parsing_and_error_recovery(self):
        from core.base_manager import BaseManager

        mgr = BaseManager()
        self.assertTrue(mgr._parse_status("downloading foo 75%"))
        self.assertTrue(mgr._parse_status("checking dependencies"))
        self.assertIsNone(mgr._parse_status("nothing to report"))

        outputs = []
        mgr._last_output_lines = ["target not found: nonexistent"]
        mgr._suggest_error_recovery(outputs.append)
        self.assertEqual(len(outputs), 1)
        self.assertIn("pac", outputs[0].lower())

    def test_specific_cause_beats_failed_commit(self):
        from core.base_manager import BaseManager

        for reason, advice in (
            ("(conflicting files)", "pacman -Qo"),
            ("(invalid or corrupted package)", "corrupted"),
            ("(unexpected error)", "pacman -Syyu"),
        ):
            mgr = BaseManager()
            mgr._last_output_lines = [f"error: failed to commit transaction {reason}"]
            mgr._suggest_error_recovery(None)
            with self.subTest(reason=reason):
                self.assertIn(advice, mgr.last_error_hint)


class TestSilentCommand(unittest.TestCase):
    def test_silence_is_reported_and_every_line_arrives(self):
        import subprocess

        from core import base_manager

        manager = base_manager.BaseManager()
        outputs = []
        script = "echo start; sleep 1; printf 'end\\nlast'"
        with patch.object(base_manager, "STATUS_UPDATE_INTERVAL", 0.3):
            process = subprocess.Popen(["sh", "-c", script], stdout=subprocess.PIPE)
            manager._read_process_output(process, None, outputs.append)
            process.wait()
        lines = [o for o in outputs if o != base_manager._("Still working...")]
        self.assertEqual(lines, ["start", "end", "last"])
        # The silent second is reported, between the lines around it.
        still = outputs.index(base_manager._("Still working..."))
        self.assertEqual(outputs[still - 1], "start")


class TestKernelManagerExtra(unittest.TestCase):
    def _make_manager(self):
        with patch("core.kernel_manager.get_logger"):
            from core.kernel_manager import KernelManager

            mgr = KernelManager()
            mgr._lts_versions = ["66", "612"]
            return mgr

    def test_get_running_kernel_package_matches_and_falls_back(self):
        mgr = self._make_manager()
        with (
            patch.object(
                mgr,
                "get_installed_kernels",
                return_value=[
                    {"name": "linux612", "version": "6.12.10-1"},
                    {"name": "linux66", "version": "6.6.70-1"},
                ],
            ),
            patch.object(mgr, "get_running_kernel", return_value="6.12.10-1-MANJARO"),
        ):
            self.assertEqual(mgr.get_running_kernel_package(), "linux612")

        with (
            patch.object(
                mgr,
                "get_installed_kernels",
                return_value=[{"name": "linux612", "version": "6.12.9-1"}],
            ),
            patch.object(mgr, "get_running_kernel", return_value="6.12.10-1-MANJARO"),
        ):
            self.assertEqual(mgr.get_running_kernel_package(), "linux612")

    @patch("subprocess.run")
    def test_search_kernel_packages_filters_and_parses_results(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=(
                "core/linux612 6.12.10-1\n"
                "extra/python 3.13.0-1\n"
                "core/linux612-headers 6.12.10-1\n"
            ),
        )
        mgr = self._make_manager()
        kernels = mgr._search_kernel_packages("linux")
        self.assertEqual(
            kernels,
            [{"name": "linux612", "version": "6.12.10-1", "repository": "core"}],
        )

    def test_get_kernel_modules_includes_headers_and_repo_filter(self):
        mgr = self._make_manager()
        mgr.package_manager = MagicMock()
        mgr.package_manager.get_installed_packages.return_value = [
            {"name": "linux612-headers"},
            {"name": "linux612-nvidia-550xx"},
            {"name": "mesa"},
        ]

        with (
            patch.object(mgr, "get_running_kernel_package", return_value="linux612"),
            patch.object(
                mgr,
                "_filter_existing_in_repos",
                return_value=["linux619-headers", "linux619-nvidia-550xx"],
            ),
        ):
            modules = mgr._get_kernel_modules("linux619")

        self.assertEqual(modules, ["linux619-headers", "linux619-nvidia-550xx"])

    def test_obsolete_kernels_skip_running_kernel(self):
        obsolete = self._make_manager().compute_obsolete_kernels(
            [
                {"name": "linux66", "version": "6.6.70-1"},
                {"name": "linux612", "version": "6.12.10-1"},
            ],
            [{"name": "linux612", "version": "6.12.10-1"}],
            "linux612",
        )
        self.assertEqual(len(obsolete), 1)
        self.assertEqual(obsolete[0]["name"], "linux66")
        self.assertTrue(obsolete[0]["obsolete"])

    def _read_repositories(self, returncode, stdout="", stderr="", empty=()):
        """The kernels of a machine whose pacman answered this, the obsolete
        ones among them, and the manager."""
        from core import kernel_manager, package_manager

        mgr = self._make_manager()
        mgr.package_manager = MagicMock()
        mgr.package_manager.get_installed_packages.return_value = [
            {"name": "linux66", "version": "6.6.70-1"},
            {"name": "linux-big73", "version": "7.3.9-2"},
        ]

        def run(cmd, **_options):
            if cmd[0] == "pacman-conf":
                return SimpleNamespace(returncode=0, stdout="core\nbig\n", stderr="")
            return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

        with TemporaryDirectory() as directory:
            for name in empty:
                (Path(directory) / f"{name}.db").touch()
            with (
                patch.object(mgr, "_modules_dir", Path(directory) / "modules"),
                patch.object(package_manager, "_PACMAN_SYNC_DIR", Path(directory)),
                patch.object(kernel_manager.subprocess, "run", side_effect=run),
            ):
                available = mgr.get_available_kernels()
                obsolete = mgr.compute_obsolete_kernels(
                    mgr.get_installed_kernels(), available, "linux-big73"
                )
        return available, [k["name"] for k in obsolete], mgr

    # pacman 7 in the C locale, recorded with copies of the databases.
    INCOMPLETE_READS = (
        (
            1,
            "",
            "warning: database file for 'core' does not exist (use '-Sy' to download)\n",
        ),
        (1, "", ""),
        (
            0,
            "big/linux-big73 7.3.11-1\n",
            "warning: database file for 'core' does not exist (use '-Sy' to download)\n",
        ),
        (
            0,
            "big/linux-big73 7.3.11-1\n",
            "error: could not open file /sync/core.db: Unrecognized archive format\n",
        ),
        (
            0,
            "big/linux-big73 7.3.11-1\n",
            "error: could not parse package description file 'x/desc' from db 'core'\n",
        ),
    )

    def test_incomplete_read_makes_no_kernel_obsolete(self):
        for returncode, stdout, stderr in self.INCOMPLETE_READS:
            available, obsolete, mgr = self._read_repositories(
                returncode, stdout, stderr
            )
            with self.subTest(returncode=returncode, stderr=stderr):
                self.assertEqual(obsolete, [])
                self.assertTrue(mgr.repository_errors)
                kernels = {k["name"]: k for k in available}
                self.assertEqual(sorted(kernels), ["linux-big73", "linux66"])
                self.assertEqual(kernels["linux66"]["source"], "unknown")

    def test_empty_database_makes_no_kernel_obsolete(self):
        # pacman reads a file of zero bytes as a repository without packages.
        answer = "big/linux-big73 7.3.11-1\n"
        _available, obsolete, mgr = self._read_repositories(0, answer, empty=["core"])
        self.assertEqual(obsolete, [])
        self.assertTrue(mgr.repository_errors)
        # A disabled repository is not read at all.
        _available, obsolete, _mgr = self._read_repositories(0, answer, empty=["old"])
        self.assertEqual(obsolete, ["linux66"])

    def test_unrelated_warnings_keep_obsolete_kernels(self):
        for stderr in (
            "",
            "warning: linux66: local (6.6.70-1) is newer than core (6.6.60-1)\n",
            "warning: config file /etc/pacman.conf, line 9: directive 'X' not known\n",
        ):
            available, obsolete, mgr = self._read_repositories(
                0, "big/linux-big73 7.3.11-1\n", stderr
            )
            with self.subTest(stderr=stderr):
                self.assertEqual(obsolete, ["linux66"])
                self.assertEqual([k["name"] for k in available], ["linux-big73"])
                self.assertEqual(mgr.repository_errors, [])

    def test_missing_kernel_list_makes_no_kernel_obsolete(self):
        # What the interface passes when listing the kernels failed.
        mgr = self._make_manager()
        installed = [{"name": "linux66", "version": "6.6.70-1"}]
        self.assertEqual(mgr.compute_obsolete_kernels(installed, [], ""), [])

    def test_install_and_remove_kernel_use_precomputed_packages(self):
        mgr = self._make_manager()
        mgr._thread_launcher = lambda target, args: target(*args)
        with (
            patch.object(mgr, "run_pamac_installer") as pamac,
            patch.object(mgr, "_pamac_transaction") as transaction,
            patch.object(mgr, "running_kernel_in", return_value=None),
        ):
            mgr.install_kernel(
                {"name": "linux612"}, packages=["linux612", "linux612-headers"]
            )
            mgr.remove_kernels(
                [{"name": "linux612"}], packages=["linux612", "linux612-headers"]
            )

        self.assertEqual(pamac.call_args.args[0], ["linux612", "linux612-headers"])
        self.assertEqual(
            transaction.call_args.args[1], ["linux612", "linux612-headers"]
        )

    def test_obsolete_kernels_leave_in_one_transaction(self):
        mgr = self._make_manager()
        mgr._thread_launcher = lambda target, args: target(*args)
        modules = {"linux66": ["linux66-headers"], "linux61": ["linux61-nvidia"]}
        with (
            patch.object(mgr, "_pamac_transaction") as transaction,
            patch.object(mgr, "running_kernel_in", return_value=None),
            patch.object(mgr, "_get_installed_kernel_modules", side_effect=modules.get),
        ):
            mgr.remove_kernels([{"name": "linux66"}, {"name": "linux61"}])

        transaction.assert_called_once()
        self.assertEqual(
            transaction.call_args.args[1],
            ["linux66", "linux66-headers", "linux61", "linux61-nvidia"],
        )

    def test_removal_runs_off_calling_thread(self):
        # The interface calls remove_kernels on its main loop.
        mgr = self._make_manager()
        launched = []
        mgr._thread_launcher = lambda target, args: launched.append(target)
        with (
            patch.object(mgr, "running_kernel_in") as running,
            patch.object(mgr, "_get_installed_kernel_modules") as modules,
        ):
            mgr.remove_kernels([{"name": "linux66"}])
        running.assert_not_called()
        modules.assert_not_called()
        self.assertEqual(len(launched), 1)


class TestMesaManagerExtra(unittest.TestCase):
    def _make_manager(self):
        with patch("core.mesa_manager.get_logger"):
            from core.mesa_manager import MesaManager

            mgr = MesaManager()
            mgr.drivers = [
                {
                    "id": "stable",
                    "name": "mesa",
                    "packages": ["mesa"],
                    "conflicts": [],
                },
                {
                    "id": "tkg-stable",
                    "name": "mesa-tkg-stable",
                    "packages": ["mesa-tkg-stable"],
                    "detect_package": "mesa-tkg-stable",
                    "conflicts": ["mesa"],
                },
            ]
            return mgr

    def test_get_available_drivers_marks_active_from_installed_set(self):
        mgr = self._make_manager()
        drivers = mgr.get_available_drivers(installed_set={"mesa-tkg-stable"})
        active = {driver["id"]: driver["active"] for driver in drivers}
        self.assertFalse(active["stable"])
        self.assertTrue(active["tkg-stable"])

    def test_packages_available_parses_multiple_name_blocks(self):
        mgr = self._make_manager()
        fake_out = (
            "Repository    : extra\n"
            "Name           : mesa\n"
            "Version        : 25.0-1\n"
            "\n"
            "Repository    : extra\n"
            "Name           : vulkan-radeon\n"
            "Version        : 25.0-1\n"
        )
        result = MagicMock()
        result.stdout = fake_out
        result.returncode = 0
        with patch("core.mesa_manager.subprocess.run", return_value=result):
            found = mgr._packages_available(["mesa", "vulkan-radeon", "bogus"])
        self.assertEqual(found, {"mesa", "vulkan-radeon"})


class TestLoggingAndExceptions(unittest.TestCase):
    def test_setup_logging_warns_when_file_handler_fails(self):
        from core.constants import APP_NAME
        from core.logging_config import setup_logging

        with (
            patch("core.logging_config.os.makedirs"),
            patch(
                "core.logging_config.RotatingFileHandler",
                side_effect=OSError("no disk"),
            ),
        ):
            logger = setup_logging(console_output=True, file_output=True)

        self.assertEqual(logger.name, APP_NAME)
        self.assertTrue(logger.handlers)

    def test_init_app_logging_uses_debug_level(self):
        from core import logging_config

        with patch.object(logging_config, "setup_logging") as setup:
            logging_config.init_app_logging(debug=True)
            self.assertEqual(setup.call_args.kwargs["level"], logging.DEBUG)


class TestRepoPackageSet(unittest.TestCase):
    def test_failed_lookup_retried(self):
        import subprocess

        from core import package_manager

        failed = subprocess.CompletedProcess([], 1, stdout="")
        partial = subprocess.CompletedProcess(
            [],
            0,
            stdout="mesa\n",
            stderr="warning: database file for 'extra' does not exist "
            "(use '-Sy' to download)\n",
        )
        listed = subprocess.CompletedProcess([], 0, stdout="mesa\nlinux\n", stderr="")
        with (
            patch.object(package_manager, "_repo_cache", None),
            patch.object(package_manager, "_PACMAN_SYNC_DIR", Path("/nonexistent")),
            patch.object(
                package_manager.subprocess, "run", side_effect=[failed, partial, listed]
            ),
        ):
            self.assertEqual(package_manager.fetch_repo_package_set(), set())
            self.assertEqual(package_manager.fetch_repo_package_set(), {"mesa"})
            self.assertEqual(
                package_manager.fetch_repo_package_set(), {"mesa", "linux"}
            )


class TestShippedDatabase(unittest.TestCase):
    """An entry nothing can match is never suggested to anyone."""

    def setUp(self):
        from core.driver_database import DriverDatabase

        self.db = DriverDatabase()

    def test_every_driver_names_exact_devices(self):
        hex4 = "[0-9A-F]{4}"
        for module in self.db.modules:
            with self.subTest(module=module.name):
                ids = [*module.pci_ids, *module.usb_ids, *module.sdio_ids]
                self.assertTrue(ids)
                for vendor, device in ids:
                    self.assertRegex(f"{vendor}:{device}", f"^{hex4}:{hex4}$")

    def test_every_firmware_lists_files(self):
        for entry in self.db.firmware:
            # Installs the other firmware packages, holds no file.
            if entry.name == "mkinitcpio-firmware":
                continue
            with self.subTest(firmware=entry.name):
                self.assertTrue(entry.firmware_files)

    def test_descriptions_fit_a_line_of_the_notice_cache(self):
        for entry in self.db.all_entries():
            with self.subTest(entry=entry.name):
                self.assertRegex(entry.description, r"^[^\t\n]+$")

    def test_every_printer_and_scanner_names_a_brand(self):
        for entry in [*self.db.printers, *self.db.scanners]:
            with self.subTest(entry=entry.name):
                self.assertTrue(entry.usb_ids or entry.usb_vendor_ids)
