"""usr/bin/big-driver-manager-cli: parsing, validation and what it executes."""

import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "usr" / "bin" / "big-driver-manager-cli"


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("bdm_cli", str(CLI))
    spec = importlib.util.spec_from_loader("bdm_cli", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


cli = _load_cli()


class TestExecution(unittest.TestCase):
    def test_loads_checkout_core(self):
        core = REPO_ROOT / "usr/share/big-driver-manager-cli"
        self.assertTrue(Path(cli.gpu_cli.__file__).resolve().is_relative_to(core))

    def _run_as_root(self, argv):
        with (
            patch.object(cli, "is_root", return_value=True),
            patch.object(cli.kernel_cli, "is_root", return_value=True),
            patch.object(cli.os, "execve") as execve,
        ):
            code = cli.main(argv)
        return code, execve

    def test_package_verbs_ask_pamac_as_the_caller(self):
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
                patch.object(cli, "is_root", return_value=False),
                patch.object(cli.kernel_cli, "run_pamac", return_value=0) as pamac,
                patch.object(cli.kernel_cli, "elevate") as elevate,
                patch.object(cli.os, "execve") as execve,
                patch.object(cli.KernelManager, "running_kernel_in", return_value=None),
                patch.object(cli, "_removal_targets", return_value=[]),
                patch.object(cli, "_still_installed", return_value=[]),
            ):
                self.assertEqual(cli.main(list(argv)), 0)
            pamac.assert_called_once_with(expected)
            elevate.assert_not_called()
            execve.assert_not_called()

    def test_root_off_live_media_refused(self):
        # A kept polkit authorization must not hand Pamac, run as root, to
        # whoever holds stdin.
        with TemporaryDirectory() as t:
            for argv in (["install", "x"], ["remove", "--recursive", "x"]):
                with (
                    self.subTest(argv=argv),
                    patch.object(cli.gpu_cli, "LIVE_MARKER", Path(t) / "absent"),
                    patch.object(cli.KernelManager, "running_kernel_in") as kernel,
                    patch.object(cli.kernel_cli, "run_pamac") as pamac,
                    patch.object(cli, "_still_installed") as still,
                ):
                    code, execve = self._run_as_root(argv)
                self.assertEqual(code, cli.EXIT_USAGE)
                for never_run in (kernel, pamac, still, execve):
                    never_run.assert_not_called()

    def test_remove_kept_by_pamac_fails(self):
        # Pamac's --unneeded leaves a package others need and still exits 0.
        with (
            patch.object(cli, "is_root", return_value=False),
            patch.object(cli.KernelManager, "running_kernel_in", return_value=None),
            patch.object(cli.kernel_cli, "run_pamac", return_value=0),
            patch.object(cli, "_still_installed", return_value=["mesa"]),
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
                patch.object(cli.kernel_cli, "run_pamac") as pamac,
                redirect_stderr(errors),
            ):
                self.assertEqual(cli.main(argv), 1)
            self.assertIn("could not open database", errors.getvalue())
            pamac.assert_not_called()

    def test_recursive_removal_keeps_running_kernel(self):
        # The meta package frees the running kernel it depends on.
        freed = subprocess.CompletedProcess([], 0, stdout="linux-big\nlinux-big72\n")
        with (
            patch.object(cli, "is_root", return_value=False),
            patch.object(cli.subprocess, "run", return_value=freed) as run,
            patch.object(
                cli.KernelManager, "running_kernel_owner", return_value="linux-big72"
            ),
            patch.object(
                cli.KernelManager, "get_running_kernel_package", return_value=""
            ),
            patch.object(cli.kernel_cli, "run_pamac") as pamac,
        ):
            self.assertEqual(cli.main(["remove", "--recursive", "linux-big"]), 1)
        self.assertEqual(run.call_args.args[0][:2], ["pacman", "-Rsup"])
        pamac.assert_not_called()

    def test_unresolvable_removal_frees_nothing(self):
        # pacman prints why it cannot remove on stdout: no package names there.
        refused = subprocess.CompletedProcess(
            [], 1, stdout=":: removing mkinitcpio breaks dependency 'linux-big72'\n"
        )
        args = cli._parser("big-drivers").parse_args(["remove", "--recursive", "x"])
        with patch.object(cli.subprocess, "run", return_value=refused) as run:
            self.assertEqual(cli._removal_targets(args), ["x"])
        self.assertEqual(run.call_args.args[0][:2], ["pacman", "-Rsup"])

    def test_failed_or_declined_pamac_fails(self):
        for argv in (["install", "x"], ["remove", "x"]):
            with (
                self.subTest(argv=argv),
                patch.object(cli, "is_root", return_value=False),
                patch.object(cli.KernelManager, "running_kernel_in", return_value=None),
                patch.object(cli.kernel_cli, "run_pamac", return_value=1),
                patch.object(cli, "_still_installed", return_value=[]),
            ):
                self.assertEqual(cli.main(argv), 1)

    def test_root_hears_invalid_name_first(self):
        err = io.StringIO()
        with (
            TemporaryDirectory() as t,
            patch.object(cli.gpu_cli, "LIVE_MARKER", Path(t) / "absent"),
            patch.object(cli.kernel_cli, "is_root", return_value=True),
            redirect_stderr(err),
        ):
            code, _execve = self._run_as_root(["install", "--", "-x"])
        self.assertEqual(code, cli.EXIT_USAGE)
        self.assertIn("invalid package name", err.getvalue())

    def test_root_refused_before_asking(self):
        for argv in (["kernel", "remove", "linux-big72"], ["mesa", "apply", "stable"]):
            with (
                self.subTest(argv=argv),
                patch.object(cli.kernel_cli, "is_root", return_value=True),
                patch.object(cli.kernel_cli, "confirm") as confirm,
                patch.object(cli.kernel_cli, "_summary"),
                patch.object(cli.kernel_cli, "KernelManager") as manager,
                patch.object(cli.mesa_cli, "MesaManager"),
                patch.object(cli.mesa_cli, "_driver", return_value={"id": "stable"}),
                patch.object(cli.mesa_cli, "_describe"),
            ):
                kernel = {"name": "linux-big72", "source": "repo"}
                other = {"name": "linux-big71", "source": "repo"}
                manager.return_value.get_installed_kernels.return_value = [
                    kernel,
                    other,
                ]
                manager.return_value.get_modules_for_remove.return_value = []
                manager.return_value.running_kernel_in.return_value = None
                self.assertEqual(cli.main(argv), cli.EXIT_USAGE)
            confirm.assert_not_called()

    def test_pamac_never_runs_as_root(self):
        # Every verb that hands packages to Pamac: gpu remove stands for
        # kernel, mesa and gpu install, which reach Pamac the same way.
        with (
            TemporaryDirectory() as t,
            patch.object(cli.gpu_cli, "LIVE_MARKER", Path(t) / "absent"),
            patch.object(cli.gpu_cli, "is_root", return_value=True),
            patch.object(cli.kernel_cli, "is_root", return_value=True),
            patch.object(
                cli.gpu_cli.gpu, "installed_packages", return_value={"nvidia-utils"}
            ),
            patch.object(cli.gpu_cli.gpu, "installed_kernels", return_value=[]),
            patch.object(cli.kernel_cli.subprocess, "Popen") as popen,
        ):
            self.assertEqual(cli.main(["gpu", "remove"]), cli.EXIT_USAGE)
            with self.assertRaises(cli.PrivilegedRequestError):
                cli.kernel_cli.run_pamac(["install", "linux-big"])
        popen.assert_not_called()

    def test_removed_package_provided_by_another_is_gone(self):
        # libglvnd provides libgl: the removed name itself is what counts.
        result = subprocess.CompletedProcess([], 0, stdout="libglvnd\nmesa\n")
        with patch.object(cli.subprocess, "run", return_value=result) as run:
            self.assertEqual(cli._still_installed(["libgl"]), [])
            self.assertEqual(cli._still_installed(["libglvnd"]), ["libglvnd"])
        self.assertEqual(run.call_args.args[0], ["pacman", "-Qq"])

    def test_unreadable_inventory_fails_removal(self):
        failed = subprocess.CompletedProcess([], 1, stdout="")
        with (
            patch.object(cli, "is_root", return_value=False),
            patch.object(cli.KernelManager, "running_kernel_in", return_value=None),
            patch.object(cli, "_removal_targets", return_value=[]),
            patch.object(cli.kernel_cli, "run_pamac", return_value=0),
            patch.object(cli.subprocess, "run", return_value=failed),
        ):
            self.assertIsNone(cli._still_installed(["mesa"]))
            self.assertEqual(cli.main(["remove", "mesa"]), 1)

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
                    patch.object(cli.gpu_cli, "LIVE_MARKER", marker),
                    patch.object(
                        cli.KernelManager, "running_kernel_in", return_value=None
                    ),
                    patch.object(cli, "_removal_targets", return_value=[]),
                    patch.object(cli.kernel_cli, "run_pamac") as pamac,
                ):
                    _code, execve = self._run_as_root(list(argv))
                pamac.assert_not_called()
                self.assertEqual(execve.call_args.args[1], expected)

    def test_live_user_requests_stay_on_pamac(self):
        # Only root on live media uses pacman; a user's request asks Pamac.
        with TemporaryDirectory() as t:
            marker = Path(t) / "livefs-pkgs.txt"
            marker.touch()
            with (
                patch.object(cli.gpu_cli, "LIVE_MARKER", marker),
                patch.object(cli, "is_root", return_value=False),
                patch.object(cli.kernel_cli, "run_pamac", return_value=0) as pamac,
                patch.object(cli.os, "execve") as execve,
            ):
                self.assertEqual(cli.main(["install", "x"]), 0)
        pamac.assert_called_once_with(["install", "x"])
        execve.assert_not_called()

    def test_remove_refuses_the_running_kernel(self):
        from core.kernel_manager import RunningKernel

        for certain in (True, False):
            running, errors = RunningKernel("linux72", certain), io.StringIO()
            with (
                self.subTest(certain=certain),
                patch.object(cli, "is_root", return_value=False),
                patch.object(
                    cli.KernelManager, "running_kernel_in", return_value=running
                ),
                patch.object(cli.kernel_cli, "run_pamac") as pamac,
                patch.object(cli.os, "execve") as execve,
                redirect_stderr(errors),
            ):
                self.assertEqual(cli.main(["remove", "linux72"]), 1)
                self.assertIn(running.refusal, errors.getvalue())
            pamac.assert_not_called()
            execve.assert_not_called()

    def test_mhwd(self):
        _, execve = self._run_as_root(
            ["mhwd", "install", "pci", "video-nvidia", "--force"]
        )
        self.assertEqual(
            execve.call_args.args[1],
            ["/usr/bin/mhwd", "-f", "-i", "pci", "video-nvidia"],
        )

    def test_invalid_request_never_executes(self):
        code, execve = self._run_as_root(["install", "--", "--root=/mnt"])
        self.assertEqual(code, cli.EXIT_USAGE)
        execve.assert_not_called()

    def test_not_root_refuses_without_executing(self):
        with (
            patch.object(cli, "is_root", return_value=False),
            patch.object(cli.os, "execve") as execve,
        ):
            self.assertEqual(cli.main(["mhwd", "remove", "pci", "x"]), 77)
        execve.assert_not_called()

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
        env = dict(
            os.environ, BDM_CLI_DIR=str(REPO_ROOT / "usr/share/big-driver-manager-cli")
        )
        return subprocess.run(
            [sys.executable, "-I", str(CLI), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_version(self):
        result = self._run("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(result.stdout.strip())

    def test_validation_happens_before_the_root_check(self):
        result = self._run("install", "--", "-x")
        self.assertEqual(result.returncode, cli.EXIT_USAGE)
        self.assertIn("invalid package name", result.stderr)

    @unittest.skipIf(os.geteuid() == 0, "needs an unprivileged user")
    def test_refuses_to_run_unprivileged(self):
        result = self._run("mhwd", "remove", "pci", "x")
        self.assertEqual(result.returncode, 77)


class TestPolkitPolicy(unittest.TestCase):
    def test_policy_points_at_the_installed_cli(self):
        policy = (
            REPO_ROOT
            / "usr/share/polkit-1/actions/br.com.biglinux.drivermanager.cli.policy"
        ).read_text(encoding="utf-8")
        self.assertIn(
            '<annotate key="org.freedesktop.policykit.exec.path">'
            "/usr/bin/big-driver-manager-cli</annotate>",
            policy,
        )


if __name__ == "__main__":
    unittest.main()
