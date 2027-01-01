"""The command line: options, validation and what each verb runs."""

import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import kernel_cli, kernel_packages, pamac, privileged, running_system, term
from core.kernels import RunningKernel
from package_fakes import installed_list

REPO_ROOT = Path(__file__).resolve().parent.parent

CLI = REPO_ROOT / "usr" / "bin" / "big-driver-manager-cli"


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("bdm_cli", str(CLI))
    spec = importlib.util.spec_from_loader("bdm_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


cli = _load_cli()


class TestPackageVerbs(unittest.TestCase):
    def test_loads_checkout_core(self):
        core = REPO_ROOT / "usr/share/big-driver-manager-cli"
        self.assertTrue(Path(cli.gpu_cli.__file__).resolve().is_relative_to(core))

    def _run_as_root(self, argv):
        with (
            patch.object(cli.privileged, "is_root", return_value=True),
            patch.object(cli.os, "execve") as execve,
        ):
            code = cli.main(argv)
        return code, execve

    def test_package_verbs_run_pamac_as_caller(self):
        cases = {
            ("install", "--", "linux-big", "nvidia-utils"): [
                "install",
                "linux-big",
                "nvidia-utils",
            ],
            ("install", "--reinstall", "x"): ["reinstall", "x"],
            ("remove", "x"): ["remove", "--unneeded", "--no-orphans", "x"],
            ("remove", "--recursive", "x"): [
                "remove",
                "--unneeded",
                "--recursive",
                "x",
            ],
        }
        for argv, expected in cases.items():
            with (
                self.subTest(argv=argv),
                patch.object(cli.privileged, "is_root", return_value=False),
                patch.object(pamac, "run", return_value=0) as pamac_run,
                patch.object(privileged, "elevate") as elevate,
                patch.object(cli.os, "execve") as execve,
                patch.object(cli.Kernels, "running_kernel_in", return_value=None),
                patch.object(
                    cli.pacman, "removal_with_dependencies", return_value=["x"]
                ),
                patch.object(
                    cli.pacman, "installed_versions", return_value=installed_list()
                ),
            ):
                self.assertEqual(cli.main(list(argv)), 0)
            pamac_run.assert_called_once_with(expected)
            elevate.assert_not_called()
            execve.assert_not_called()

    def test_root_off_live_media_refused(self):
        # A kept polkit authorization must not hand Pamac, run as root, to
        # whoever holds stdin.
        with TemporaryDirectory() as t:
            for argv in (["install", "x"], ["remove", "--recursive", "x"]):
                with (
                    self.subTest(argv=argv),
                    patch.object(running_system, "LIVE_MARKER", Path(t) / "absent"),
                    patch.object(cli.Kernels, "running_kernel_in") as kernel,
                    patch.object(pamac, "run") as pamac_run,
                    patch.object(cli.pacman, "installed_versions") as still,
                ):
                    code, execve = self._run_as_root(argv)
                self.assertEqual(code, cli.term.EXIT_USAGE)
                for never_run in (kernel, pamac_run, still, execve):
                    never_run.assert_not_called()

    def test_remove_kept_by_pamac_fails(self):
        # Pamac's --unneeded leaves a package others need and still exits 0.
        with (
            patch.object(cli.privileged, "is_root", return_value=False),
            patch.object(cli.Kernels, "running_kernel_in", return_value=None),
            patch.object(pamac, "run", return_value=0),
            patch.object(
                cli.pacman, "installed_versions", return_value=installed_list(["mesa"])
            ),
        ):
            self.assertEqual(cli.main(["remove", "mesa"]), 1)

    def test_unreadable_package_list_fails(self):
        # Neither a list without kernels nor a traceback.
        refused = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="error: could not open database\n"
        )
        for argv in (["kernel", "list"], ["mesa", "apply", "stable", "--yes"]):
            errors = io.StringIO()
            with (
                self.subTest(argv=argv),
                patch("subprocess.run", return_value=refused),
                patch.object(kernel_cli.lts_kernels, "refresh"),
                patch.object(pamac, "run") as pamac_run,
                redirect_stderr(errors),
            ):
                self.assertEqual(cli.main(argv), 1)
            self.assertIn("could not open database", errors.getvalue())
            pamac_run.assert_not_called()

    def test_recursive_removal_keeps_running_kernel(self):
        # The meta package frees the running kernel it depends on.
        with (
            patch.object(cli.privileged, "is_root", return_value=False),
            patch.object(
                cli.pacman,
                "removal_with_dependencies",
                return_value=["linux-big", "linux-big72"],
            ),
            patch.object(
                cli.Kernels, "running_kernel_owner", return_value="linux-big72"
            ),
            patch.object(cli.Kernels, "get_running_kernel_package", return_value=""),
            patch.object(pamac, "run") as pamac_run,
        ):
            self.assertEqual(cli.main(["remove", "--recursive", "linux-big"]), 1)
        pamac_run.assert_not_called()

    def test_failed_or_declined_pamac_fails(self):
        for argv in (["install", "x"], ["remove", "x"]):
            with (
                self.subTest(argv=argv),
                patch.object(cli.privileged, "is_root", return_value=False),
                patch.object(cli.Kernels, "running_kernel_in", return_value=None),
                patch.object(pamac, "run", return_value=1),
            ):
                self.assertEqual(cli.main(argv), 1)

    def test_root_hears_invalid_name_first(self):
        err = io.StringIO()
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "absent"),
            patch.object(cli.privileged, "is_root", return_value=True),
            redirect_stderr(err),
        ):
            code, _execve = self._run_as_root(["install", "--", "-x"])
        self.assertEqual(code, cli.term.EXIT_USAGE)
        self.assertIn("invalid package name", err.getvalue())

    def test_root_refused_before_asking(self):
        for argv in (["kernel", "remove", "linux-big72"], ["mesa", "apply", "stable"]):
            with (
                self.subTest(argv=argv),
                patch.object(cli.privileged, "is_root", return_value=True),
                patch.object(term, "confirm") as confirm,
                patch.object(cli.kernel_cli, "_summary"),
                patch.object(cli.kernel_cli, "Kernels") as manager,
                patch.object(cli.mesa_cli.mesa_variants, "plan_switch_here"),
                patch.object(cli.mesa_cli, "_describe"),
            ):
                kernel = {"name": "linux-big72", "source": "repo"}
                other = {"name": "linux-big71", "source": "repo"}
                manager.return_value.get_installed_kernels.return_value = [
                    kernel,
                    other,
                ]
                manager.return_value.installed_modules.return_value = []
                manager.return_value.running_kernel_in.return_value = None
                self.assertEqual(cli.main(argv), cli.term.EXIT_USAGE)
            confirm.assert_not_called()

    def test_pamac_never_runs_as_root(self):
        # Every verb that hands packages to Pamac: gpu remove stands for
        # kernel, mesa and gpu install, which reach Pamac the same way.
        with (
            TemporaryDirectory() as t,
            patch.object(running_system, "LIVE_MARKER", Path(t) / "absent"),
            patch.object(cli.privileged, "is_root", return_value=True),
            patch.object(
                cli.pacman,
                "installed_versions",
                return_value=installed_list({"nvidia-utils"}),
            ),
            patch.object(kernel_packages, "installed_kernels", return_value=[]),
            patch.object(cli.pamac.subprocess, "Popen") as popen,
        ):
            self.assertEqual(cli.main(["gpu", "remove"]), cli.term.EXIT_USAGE)
            with self.assertRaises(cli.PrivilegedRequestError):
                pamac.run(["install", "linux-big"])
        popen.assert_not_called()

    def test_unreadable_inventory_fails_removal(self):
        with (
            patch.object(cli.privileged, "is_root", return_value=False),
            patch.object(cli.Kernels, "running_kernel_in", return_value=None),
            patch.object(pamac, "run", return_value=0),
            patch.object(
                cli.pacman, "installed_versions", side_effect=cli.CommandError("unread")
            ),
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(cli.main(["remove", "mesa"]), 1)

    def test_unwritable_file_is_an_error_message(self):
        full = OSError(28, "No space left on device", "/etc/modprobe.d/x.conf")
        with (
            patch.object(cli.gpu_cli, "run", side_effect=full),
            redirect_stderr(io.StringIO()) as said,
        ):
            self.assertEqual(cli.main(["gpu", "status"]), term.EXIT_FAILED)
        self.assertIn("/etc/modprobe.d/x.conf", said.getvalue())

    def test_live_root_requests_use_pacman(self):
        # Live media, as root: nobody there to answer Pamac.
        cases = {
            ("install", "x"): ["/usr/bin/pacman", "-S", "--noconfirm", "--needed", "x"],
            ("remove", "--recursive", "x"): [
                "/usr/bin/pacman",
                "-Rns",
                "--noconfirm",
                "x",
            ],
        }
        with TemporaryDirectory() as t:
            marker = Path(t) / "livefs-pkgs.txt"
            marker.touch()
            for argv, expected in cases.items():
                with (
                    self.subTest(argv=argv),
                    patch.object(running_system, "LIVE_MARKER", marker),
                    patch.object(cli.Kernels, "running_kernel_in", return_value=None),
                    patch.object(
                        cli.pacman, "removal_with_dependencies", return_value=["x"]
                    ),
                    patch.object(pamac, "run") as pamac_run,
                ):
                    _code, execve = self._run_as_root(list(argv))
                pamac_run.assert_not_called()
                self.assertEqual(execve.call_args.args[1], expected)

    def test_live_user_requests_stay_on_pamac(self):
        # Only root on live media uses pacman; a user's request asks Pamac.
        with TemporaryDirectory() as t:
            marker = Path(t) / "livefs-pkgs.txt"
            marker.touch()
            with (
                patch.object(running_system, "LIVE_MARKER", marker),
                patch.object(cli.privileged, "is_root", return_value=False),
                patch.object(pamac, "run", return_value=0) as pamac_run,
                patch.object(cli.os, "execve") as execve,
            ):
                self.assertEqual(cli.main(["install", "x"]), 0)
        pamac_run.assert_called_once_with(["install", "x"])
        execve.assert_not_called()

    def test_remove_refuses_the_running_kernel(self):
        for certain in (True, False):
            running, errors = RunningKernel("linux72", certain), io.StringIO()
            with (
                self.subTest(certain=certain),
                patch.object(cli.privileged, "is_root", return_value=False),
                patch.object(cli.Kernels, "running_kernel_in", return_value=running),
                patch.object(pamac, "run") as pamac_run,
                patch.object(cli.os, "execve") as execve,
                redirect_stderr(errors),
            ):
                self.assertEqual(cli.main(["remove", "linux72"]), 1)
                self.assertIn(running.refusal, errors.getvalue())
            pamac_run.assert_not_called()
            execve.assert_not_called()

    def test_invalid_request_never_executes(self):
        code, execve = self._run_as_root(["install", "--", "--root=/mnt"])
        self.assertEqual(code, cli.term.EXIT_USAGE)
        execve.assert_not_called()
        for verb in ("install", "remove"):
            with self.subTest(verb=verb), patch.object(pamac, "run") as pamac_run:
                code = cli.main(["kernel", verb, "--yes", "--", "--root=/mnt"])
                self.assertEqual(code, cli.term.EXIT_USAGE)
                pamac_run.assert_not_called()

    def test_cascade_and_overwrite_are_gone(self):
        for argv in (
            ["remove", "--cascade", "mesa"],
            ["install", "--overwrite-all", "mesa"],
        ):
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as raised:
                cli.main(argv)
            self.assertEqual(raised.exception.code, 2)


class TestAsProcess(unittest.TestCase):
    """The installed script, run the way pkexec runs it."""

    def _run(self, *args):
        return subprocess.run(
            [sys.executable, "-I", str(CLI), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_version(self):
        result = self._run("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip())

    def test_validation_happens_before_the_root_check(self):
        result = self._run("install", "--", "-x")
        self.assertEqual(result.returncode, cli.term.EXIT_USAGE)
        self.assertIn("invalid package name", result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "needs an unprivileged user")
    def test_refuses_to_run_unprivileged(self):
        result = self._run("gpu", "enable-modeset")
        self.assertEqual(result.returncode, 77)

    def test_big_drivers_is_the_same_program(self):
        link = REPO_ROOT / "usr" / "bin" / "big-drivers"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink(), Path("big-driver-manager-cli"))


class TestOptions(unittest.TestCase):
    def test_mhwd_kernel_options(self):
        self.assertEqual(
            kernel_cli.from_mhwd_kernel(["-li"]), ["kernel", "list", "--installed"]
        )
        self.assertEqual(kernel_cli.from_mhwd_kernel(["-l"]), ["kernel", "list"])
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                kernel_cli.from_mhwd_kernel(["-i", "linux612", "rmc"]),
                ["kernel", "install", "linux612"],
            )
        self.assertEqual(
            kernel_cli.from_mhwd_kernel(["-r", "linux66"]),
            ["kernel", "remove", "linux66"],
        )
        self.assertEqual(kernel_cli.from_mhwd_kernel(["gpu"]), ["gpu"])

    def test_color_options_anywhere_before_double_dash(self):
        self.assertEqual(
            cli.color_option(["kernel", "list", "--no-color"]),
            ("never", ["kernel", "list"]),
        )
        self.assertEqual(
            cli.color_option(["--color=always", "gpu"]), ("always", ["gpu"])
        )
        self.assertEqual(
            cli.color_option(["kernel", "list", "--color", "never", "-y"]),
            ("never", ["kernel", "list", "-y"]),
        )
        self.assertEqual(
            cli.color_option(["install", "--", "--no-color"]),
            ("auto", ["install", "--", "--no-color"]),
        )

    def test_kernel_and_gpu_parse(self):
        parser = cli._parser()
        args = parser.parse_args(["kernel", "install", "linux612", "-y"])
        self.assertEqual(
            (args.verb, args.kernel_action, args.yes), ("kernel", "install", True)
        )
        args = parser.parse_args(["gpu"])
        self.assertIsNone(args.gpu_action)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            parser.parse_args(["--col", "never", "gpu"])

    def test_elevate_needs_a_terminal(self):
        with (
            patch.object(kernel_cli.sys.stdin, "isatty", return_value=False),
            patch.object(privileged.os, "execvp") as execvp,
            redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(privileged.elevate(["gpu", "install"]), 77)
        execvp.assert_not_called()

    def test_elevate_runs_the_cli_through_pkexec(self):
        with (
            patch.object(kernel_cli.sys.stdin, "isatty", return_value=True),
            patch.object(privileged.os, "execvp") as execvp,
            redirect_stdout(io.StringIO()),
        ):
            privileged.elevate(["gpu", "install"])
        program, argv = execvp.call_args.args
        self.assertEqual(program, "pkexec")
        self.assertEqual(argv[1], privileged.CLI_BIN)
        self.assertEqual(argv[3:], ["gpu", "install"])
        self.assertTrue(argv[2].startswith("--color="))
