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
    cli_to_pacman,
    mhwd_args,
)

# Each form of the install and remove verbs, and the pacman arguments it runs.
VERB_FORMS = [
    (("install", [], ["a", "b"]), ["-S", "--noconfirm", "--needed", "a", "b"]),
    (("install", ["--reinstall"], ["linux-big"]), ["-S", "--noconfirm", "linux-big"]),
    (("remove", [], ["pkg"]), ["-R", "--noconfirm", "pkg"]),
    (("remove", ["--recursive"], ["pkg"]), ["-Rns", "--noconfirm", "pkg"]),
]


class TestPacmanForms(unittest.TestCase):
    def test_every_verb_form_gives_its_pacman_arguments(self):
        for (verb, flags, packages), args in VERB_FORMS:
            with self.subTest(verb=verb, flags=flags):
                self.assertEqual(cli_to_pacman(verb, flags, packages), args)

    def test_cascade_removal_is_refused(self):
        # -Rc with --noconfirm removes everything that depends on the
        # packages: for mesa, the whole desktop.
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pacman("remove", ["--cascade"], ["mesa"])

    def test_no_form_removes_in_cascade_or_overwrites_files(self):
        for options in privileged._PACMAN_FORMS.values():
            with self.subTest(options=options):
                self.assertNotIn("--overwrite", options)
                if options[0].startswith("-R"):
                    self.assertNotIn("c", options[0][2:])

    def test_unknown_verbs_are_refused(self):
        for verb in ("upgrade", "sync", "-U", ""):
            with self.subTest(verb=verb), self.assertRaises(PrivilegedRequestError):
                cli_to_pacman(verb, [], ["x"])

    def test_package_names_cannot_become_options(self):
        for name in ("-x", "--root=/", ".hidden", "a b", "a;b", "a/b", "", "linux\n"):
            with self.subTest(name=name), self.assertRaises(PrivilegedRequestError):
                cli_to_pacman("install", [], [name])

    def test_real_package_names_are_accepted(self):
        names = [
            "linux-big-nvidia-open",
            "lib32-mesa",
            "gtk+",
            "libc++",
            "python3.14",
            "r8168-dkms",
        ]
        self.assertEqual(cli_to_pacman("install", [], names)[-len(names) :], names)

    def test_no_packages_is_refused(self):
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pacman("remove", [], [])

    def test_flag_combinations_outside_the_table_are_refused(self):
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pacman("install", ["--recursive"], ["x"])
        with self.assertRaises(PrivilegedRequestError):
            cli_to_pacman("install", ["--overwrite-all"], ["x"])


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
