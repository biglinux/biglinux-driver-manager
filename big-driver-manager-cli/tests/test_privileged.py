"""core.privileged: what the interface may ask root to do, and nothing else."""

import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from core import privileged
from core.privileged import (
    PrivilegedRequestError,
    cli_command,
    cli_to_pamac,
    mhwd_args,
)

# Each form of the install and remove verbs, and the Pamac arguments it runs.
VERB_FORMS = [
    (("install", [], ["a", "b"]), ["install", "a", "b"]),
    (("install", ["--reinstall"], ["linux-big"]), ["reinstall", "linux-big"]),
    (("remove", [], ["pkg"]), ["remove", "--unneeded", "--no-orphans", "pkg"]),
    (
        ("remove", ["--recursive"], ["pkg"]),
        ["remove", "--unneeded", "--recursive", "pkg"],
    ),
]


class TestPamacForms(unittest.TestCase):
    def test_verb_forms_give_pamac_arguments(self):
        for (verb, flags, packages), args in VERB_FORMS:
            with self.subTest(verb=verb, flags=flags):
                self.assertEqual(cli_to_pamac(verb, flags, packages), args)

    def test_no_form_answers_for_the_user(self):
        # Pamac must ask: no form may force its answers or remove in cascade.
        for options in privileged._PAMAC_FORMS.values():
            with self.subTest(options=options):
                for forced in ("--no-confirm", "--cascade", "--overwrite"):
                    self.assertNotIn(forced, options)
                # Pamac's remove cascades unless told to keep what others need.
                if options[0] == "remove":
                    self.assertIn("--unneeded", options)

    def test_live_pacman_refuses_option_names(self):
        # Root's pacman must never read a package name as an option.
        for name in ("-rf", "--overwrite=*", ""):
            with self.subTest(name=name), self.assertRaises(PrivilegedRequestError):
                privileged.cli_to_pacman("install", [], [name])

    def test_live_pacman_forms(self):
        self.assertEqual(
            privileged.cli_to_pacman("remove", [], ["x"]),
            ["/usr/bin/pacman", "-R", "--noconfirm", "x"],
        )
        for options in privileged._PACMAN_FORMS.values():
            # With --noconfirm a cascade removes the whole desktop for mesa.
            self.assertFalse(
                any(o.startswith("-Rc") or o == "--cascade" for o in options)
            )

    def test_unknown_verbs_are_refused(self):
        for verb in ("upgrade", "sync", "-U", ""):
            with self.subTest(verb=verb), self.assertRaises(PrivilegedRequestError):
                cli_to_pamac(verb, [], ["x"])

    def test_package_names_cannot_become_options(self):
        for name in ("-x", "--root=/", ".hidden", "a b", "a;b", "a/b", "", "linux\n"):
            with self.subTest(name=name), self.assertRaises(PrivilegedRequestError):
                cli_to_pamac("install", [], [name])

    def test_real_package_names_are_accepted(self):
        names = [
            "linux-big-nvidia-open",
            "lib32-mesa",
            "gtk+",
            "libc++",
            "python3.14",
            "r8168-dkms",
        ]
        self.assertEqual(cli_to_pamac("install", [], names)[-len(names) :], names)

    def test_no_packages_is_refused(self):
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pamac("remove", [], [])

    def test_flag_combinations_outside_the_table_are_refused(self):
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pamac("install", ["--recursive"], ["x"])
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pamac("install", ["--overwrite-all"], ["x"])


class TestMhwd(unittest.TestCase):
    def test_arguments(self):
        self.assertEqual(
            mhwd_args("install", "pci", "video-nvidia"), ["-i", "pci", "video-nvidia"]
        )
        self.assertEqual(
            mhwd_args("install", "pci", "video-nvidia", force=True),
            ["-f", "-i", "pci", "video-nvidia"],
        )
        self.assertEqual(mhwd_args("remove", "usb", "x"), ["-r", "usb", "x"])

    def test_invalid_requests(self):
        for call in (
            lambda: mhwd_args("purge", "pci", "x"),
            lambda: mhwd_args("install", "isa", "x"),
            lambda: mhwd_args("install", "pci", "x;reboot"),
            lambda: mhwd_args("install", "pci", "-f"),
            lambda: mhwd_args("install", "pci", "video-nvidia\n"),
            lambda: mhwd_args("remove", "pci", "x", force=True),
        ):
            with self.assertRaises(PrivilegedRequestError):
                call()


class TestCommands(unittest.TestCase):
    def test_unprivileged_goes_through_pkexec_and_the_cli(self):
        with patch.object(privileged, "is_root", return_value=False):
            self.assertEqual(
                cli_command(["gpu", "install"]),
                ["pkexec", privileged.CLI_BIN, "gpu", "install"],
            )

    def test_root_runs_the_cli_directly(self):
        with patch.object(privileged, "is_root", return_value=True):
            self.assertEqual(
                cli_command(["gpu", "install"]),
                [privileged.CLI_BIN, "gpu", "install"],
            )


class TestEnvironment(unittest.TestCase):
    def test_root_never_runs_another_command_line(self):
        # A child process: reloading core.privileged here would give the
        # modules that imported it a second PrivilegedRequestError class.
        probe = (
            "import os, sys; sys.path.insert(0, sys.argv[1]); "
            "os.geteuid = lambda: int(sys.argv[2]); "
            "from core import privileged; print(privileged.CLI_BIN)"
        )
        share = str(Path(privileged.__file__).resolve().parent.parent)
        for euid, expected in (
            (1000, "/tmp/cli"),
            (0, "/usr/bin/big-driver-manager-cli"),
        ):
            with self.subTest(euid=euid):
                result = subprocess.run(
                    [sys.executable, "-I", "-c", probe, share, str(euid)],
                    env={**os.environ, "BDM_CLI_BIN": "/tmp/cli"},
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(result.stdout.strip(), expected)


if __name__ == "__main__":
    unittest.main()
