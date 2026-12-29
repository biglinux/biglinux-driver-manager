"""big-drivers: the kernel commands, terminal styling and the command line
around them (colour options, mhwd-kernel options, pkexec elevation)."""

import argparse
import importlib.machinery
import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from core import gpu_cli, kernel_cli, pamac, privileged, term
from core.kernel_manager import KernelInstallPlan, RunningKernel
from package_fakes import installed_list, package_lists

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI = REPO_ROOT / "usr" / "bin" / "big-driver-manager-cli"


def _load_cli():
    loader = importlib.machinery.SourceFileLoader("bdm_cli_drivers", str(CLI))
    spec = importlib.util.spec_from_loader("bdm_cli_drivers", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


cli = _load_cli()


class FakeKernels:
    """KernelManager with a fixed machine: linux-big running, linux618
    installed, linux66 obsolete, linux612 available."""

    def __init__(self, plan=None, certain=True):
        self.plan = plan
        self.certain = certain
        self.installed = [
            {
                "name": "linux-big",
                "version": "7.2.11-1",
                "installed": True,
                "big": True,
            },
            {
                "name": "linux618",
                "version": "6.18.55-1",
                "installed": True,
                "lts": True,
            },
            {"name": "linux66", "version": "6.6.100-1", "installed": True},
            {
                "name": "6.9.0-custom",
                "version": "6.9.0-custom",
                "installed": True,
                "source": "manual",
            },
        ]
        self.repository_errors = []
        self.available = [
            {"name": "linux-big", "version": "7.2.11-2", "repository": "community"},
            {"name": "linux612", "version": "6.12.112-1", "repository": "core"},
            {"name": "linux618", "version": "6.18.55-1", "repository": "core"},
            {"name": "6.9.0-custom", "version": "6.9.0-custom", "source": "manual"},
        ]

    def get_running_kernel_package(self):
        return "linux-big"

    def running_kernel_in(self, packages):
        running = self.get_running_kernel_package()
        return RunningKernel(running, self.certain) if running in packages else None

    def get_installed_kernels(self):
        return [dict(k) for k in self.installed]

    def get_available_kernels(self):
        return [dict(k) for k in self.available]

    def compute_obsolete_kernels(self, installed, available, running):
        from core.kernel_manager import KernelManager

        return KernelManager.compute_obsolete_kernels(installed, available, running)

    def plan_kernel_install(self, name):
        return self.plan or KernelInstallPlan(
            name, [name, f"{name}-headers", f"{name}-nvidia"]
        )

    def installed_modules(self, name):
        return [f"{name}-headers", f"{name}-nvidia"]


def _args(**values):
    defaults = {"yes": False, "json": False, "installed": False}
    return argparse.Namespace(**{**defaults, **values})


def _run(function, args, manager, installed=frozenset(), stdin_tty=False, pamac_code=0):
    out, err = io.StringIO(), io.StringIO()
    with (
        patch.object(kernel_cli, "KernelManager", return_value=manager),
        patch.object(
            kernel_cli.pacman,
            "installed_versions",
            return_value=installed_list(installed),
        ),
        patch.object(pamac, "run", return_value=pamac_code) as pamac_run,
        patch.object(privileged, "elevate", return_value=0) as elevate,
        patch.object(kernel_cli.sys.stdin, "isatty", return_value=stdin_tty),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        code = function(args)
    return code, out.getvalue(), err.getvalue(), pamac_run, elevate


class TestKernelList(unittest.TestCase):
    def test_lists_repository_installed_and_obsolete_kernels(self):
        code, out, _err, _p, _e = _run(kernel_cli._list, _args(), FakeKernels())
        self.assertEqual(code, 0)
        for name in ("linux-big", "linux612", "linux618", "linux66", "6.9.0-custom"):
            self.assertIn(name, out)
        self.assertIn("big-drivers kernel remove linux66", out)
        self.assertNotIn("\033[", out)  # not a terminal: no colour

    def test_installed_version_and_the_newer_one(self):
        manager = FakeKernels()
        kernels, obsolete, running = kernel_cli.collect_kernels(manager, False)
        big = next(k for k in kernels if k["name"] == "linux-big")
        self.assertEqual(kernel_cli._version(big), "7.2.11-1 → 7.2.11-2")
        self.assertEqual([k["name"] for k in obsolete], ["linux66"])
        self.assertEqual(running, "linux-big")

    def test_installed_only(self):
        kernels, _obsolete, _running = kernel_cli.collect_kernels(FakeKernels(), True)
        self.assertEqual(
            sorted(k["name"] for k in kernels),
            ["6.9.0-custom", "linux-big", "linux618", "linux66"],
        )

    def test_json_for_other_programs(self):
        code, out, _err, _p, _e = _run(
            kernel_cli._list, _args(json=True, installed=True), FakeKernels()
        )
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(data["running_package"], "linux-big")
        by_name = {k["name"]: k for k in data["kernels"]}
        self.assertTrue(by_name["linux-big"]["running"])
        self.assertEqual(by_name["linux-big"]["version"], "7.2.11-1")
        self.assertEqual(by_name["linux-big"]["repository_version"], "7.2.11-2")
        self.assertTrue(by_name["linux66"]["obsolete"])
        self.assertTrue(all(k["installed"] for k in data["kernels"]))


class TestKernelObsolete(unittest.TestCase):
    def test_kernels_that_left_the_repositories(self):
        code, out, _err, _p, _e = _run(kernel_cli._obsolete, _args(), FakeKernels())
        self.assertEqual(code, 0)
        self.assertIn("big-drivers kernel remove linux66", out)
        self.assertNotIn("kernel remove linux618", out)

    def test_unread_repositories_are_an_error(self):
        manager = FakeKernels()
        manager.available[1:] = [{**manager.installed[2], "source": "unknown"}]
        manager.repository_errors = ["error: core.db is damaged"]
        for json_output in (False, True):
            code, out, err, _p, _e = _run(
                kernel_cli._obsolete, _args(json=json_output), manager
            )
            with self.subTest(json=json_output):
                self.assertEqual((code, out), (1, ""))
                self.assertIn("core.db is damaged", err)


class TestKernelInstall(unittest.TestCase):
    def test_installs_kernel_headers_and_modules(self):
        code, out, _err, pamac_run, _e = _run(
            kernel_cli._install, _args(name="linux612", yes=True), FakeKernels()
        )
        self.assertEqual(code, 0)
        pamac_run.assert_called_once_with(
            ["install", "linux612", "linux612-headers", "linux612-nvidia"]
        )
        self.assertIn("linux612-nvidia", out)

    def test_only_what_is_missing(self):
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._install,
            _args(name="linux618", yes=True),
            FakeKernels(),
            installed={"linux618", "linux618-headers", "linux618-nvidia"},
        )
        self.assertEqual(code, 0)
        pamac_run.assert_not_called()

    def test_warning_comes_before_the_question(self):
        packages = ["linux618", "linux618-headers"]
        plan = KernelInstallPlan("linux618", packages, warning="no linux618-nvidia")
        for yes, answer in ((True, None), (False, "n")):
            asked = []

            def ask(prompt, asked=asked, answer=answer):
                asked.append(kernel_cli.sys.stdout.getvalue())
                return answer

            with self.subTest(yes=yes), patch("builtins.input", ask):
                _code, out, _err, _p, _e = _run(
                    kernel_cli._install,
                    _args(name="linux618", yes=yes),
                    FakeKernels(plan),
                    stdin_tty=True,
                )
                self.assertIn("no linux618-nvidia", out)
                self.assertTrue(all("no linux618-nvidia" in text for text in asked))
                self.assertEqual(len(asked), 0 if yes else 1)
        _code, out, _err, _p, _e = _run(
            kernel_cli._install,
            _args(name="linux618"),
            FakeKernels(plan),
            installed=packages,
        )
        self.assertIn("no linux618-nvidia", out)
        self.assertNotIn("all its modules", out)

    def test_blocked_plan_is_refused(self):
        plan = KernelInstallPlan("linux-big", ["linux-big"], "modules still publishing")
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._install, _args(name="linux-big", yes=True), FakeKernels(plan)
        )
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()

    def test_big_kernel_missing_wifi_refused(self):
        from core.kernel_manager import KernelManager

        offered = {"linux-big73", "linux-big73-headers"}
        manager = KernelManager(package_lists(offered=offered))
        running_modules = ["linux618-headers", "linux618-broadcom-wl"]
        with (
            patch.object(
                manager, "get_running_kernel_package", return_value="linux618"
            ),
            patch.object(manager, "installed_modules", return_value=running_modules),
            patch.object(
                manager,
                "get_available_kernels",
                return_value=[{"name": "linux-big73", "repository": "community"}],
            ),
        ):
            code, out, _err, pamac_run, _e = _run(
                kernel_cli._install, _args(name="linux-big73", yes=True), manager
            )
        self.assertEqual(code, 1)
        self.assertIn("linux-big73-broadcom-wl", out)
        pamac_run.assert_not_called()

    def _install_metapackage(self, name, repository, resolve_error=None):
        """kernel install NAME on a machine running linux618, with only the
        numbered kernels in the kernel list."""
        from core import kernel_manager
        from core.kernel_manager import KernelManager

        manager = KernelManager(package_lists(offered=repository))
        available = [{"name": "linux-big73", "repository": "community"}]
        modules = ["linux618-headers", "linux618-nvidia-open", "linux618-zfs"]
        with (
            patch.object(
                manager, "get_running_kernel_package", return_value="linux618"
            ),
            patch.object(manager, "installed_modules", return_value=modules),
            patch.object(
                kernel_manager.pacman, "install_error", return_value=resolve_error
            ),
            patch.object(manager, "get_available_kernels", return_value=available),
        ):
            return _run(kernel_cli._install, _args(name=name, yes=True), manager)

    def test_kernel_metapackages_bring_their_modules(self):
        for name in ("linux-big", "linux-big-lts"):
            packages = [name, f"{name}-headers", f"{name}-nvidia-open"]
            code, _out, _err, pamac_run, _e = self._install_metapackage(
                name, {*packages}
            )
            with self.subTest(name=name):
                self.assertEqual(code, 0)
                pamac_run.assert_called_once_with(["install", *packages])

    def test_kernel_metapackages_keep_the_big_kernel_rules(self):
        for name in ("linux-big", "linux-big-lts"):
            complete = {name, f"{name}-headers", f"{name}-nvidia-open"}
            for reason, repository, resolve_error in (
                (f"{name} is not available", set(), None),
                (
                    f"{name}-headers is not available",
                    complete - {f"{name}-headers"},
                    None,
                ),
                (
                    f"linux618-nvidia-open → {name}-nvidia-open",
                    complete - {f"{name}-nvidia-open"},
                    None,
                ),
                ("error: unresolved", complete, "error: unresolved"),
            ):
                code, out, _err, pamac_run, _e = self._install_metapackage(
                    name, repository, resolve_error
                )
                with self.subTest(name=name, reason=reason):
                    self.assertEqual(code, 1)
                    self.assertIn(reason, out)
                    pamac_run.assert_not_called()

    def test_unknown_kernel(self):
        code, _out, err, pamac_run, _e = _run(
            kernel_cli._install, _args(name="linux99", yes=True), FakeKernels()
        )
        self.assertEqual(code, 1)
        self.assertIn("linux99", err)
        pamac_run.assert_not_called()

    def test_unread_repositories_are_named(self):
        manager = FakeKernels()
        manager.repository_errors = ["database file for 'core' does not exist"]
        for function, args, expected in (
            (kernel_cli._install, _args(name="linux99", yes=True), 1),
            (kernel_cli._list, _args(), 0),
        ):
            with self.subTest(function=function.__name__):
                code, _out, err, _pamac, _e = _run(function, args, manager)
                self.assertEqual(code, expected)
                self.assertIn("'core' does not exist", err)
                self.assertNotIn("linux99", err)

    def test_kernel_changed_before_a_late_failure_is_said(self):
        old = {"linux-big", "linux612", "linux618"}
        for function, name, after in (
            (kernel_cli._install, "linux612", old | {"linux612-headers"}),
            (kernel_cli._remove, "linux618", old - {"linux618"}),
        ):
            for now, said in ((after, "later step failed"), (old, "exit code 1")):
                manager = FakeKernels()
                err = io.StringIO()
                with (
                    self.subTest(function=function.__name__, said=said),
                    patch.object(kernel_cli, "KernelManager", return_value=manager),
                    patch.object(
                        kernel_cli.pacman,
                        "installed_versions",
                        side_effect=[installed_list(old), installed_list(now)],
                    ),
                    patch.object(pamac, "run", return_value=1),
                    patch.object(privileged, "refuse_root"),
                    redirect_stdout(io.StringIO()),
                    redirect_stderr(err),
                ):
                    self.assertEqual(function(_args(name=name, yes=True)), 1)
                    self.assertIn(said, err.getvalue())

    def test_kernels_outside_repositories_refused(self):
        manager = FakeKernels()
        manager.available.append(
            {"name": "linux-mine", "version": "7.0.0-1", "source": "local"}
        )
        for name in ("6.9.0-custom", "linux-mine"):
            code, _out, _err, pamac_run, _e = _run(
                kernel_cli._install, _args(name=name, yes=True), manager
            )
            with self.subTest(name=name):
                self.assertEqual(code, 1)
                pamac_run.assert_not_called()

    def test_invalid_name_is_a_usage_error(self):
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._install, _args(name="--root=/tmp", yes=True), FakeKernels()
        )
        self.assertEqual(code, 2)
        pamac_run.assert_not_called()

    def test_without_terminal_or_yes_nothing_happens(self):
        code, _out, err, pamac_run, _e = _run(
            kernel_cli._install, _args(name="linux612"), FakeKernels()
        )
        self.assertEqual(code, 1)
        self.assertIn("--yes", err)
        pamac_run.assert_not_called()

    def test_pamac_runs_as_the_calling_user(self):
        code, _out, _err, pamac_run, elevate = _run(
            kernel_cli._install, _args(name="linux612", yes=True), FakeKernels()
        )
        self.assertEqual(code, 0)
        pamac_run.assert_called_once()
        elevate.assert_not_called()

    def test_pamac_failure_is_reported(self):
        code, _out, err, _pamac, _e = _run(
            kernel_cli._install,
            _args(name="linux612", yes=True),
            FakeKernels(),
            pamac_code=1,
        )
        self.assertEqual(code, 1)
        self.assertIn("exit code 1", err)

    def test_answer_no_cancels(self):
        with patch("builtins.input", return_value="n"):
            code, _out, _err, pamac_run, _e = _run(
                kernel_cli._install,
                _args(name="linux612"),
                FakeKernels(),
                stdin_tty=True,
            )
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()

    def test_ctrl_c_at_the_question_cancels(self):
        with patch("builtins.input", side_effect=KeyboardInterrupt):
            try:
                code, _out, _err, pamac_run, _e = _run(
                    kernel_cli._install,
                    _args(name="linux612"),
                    FakeKernels(),
                    stdin_tty=True,
                )
            except KeyboardInterrupt:
                self.fail("Ctrl+C at the question ended in a traceback")
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()

    def test_enter_accepts_the_default_yes(self):
        with patch("builtins.input", return_value=""):
            code, _out, _err, pamac_run, _e = _run(
                kernel_cli._install,
                _args(name="linux612"),
                FakeKernels(),
                stdin_tty=True,
            )
        self.assertEqual(code, 0)
        pamac_run.assert_called_once()


class TestKernelRemove(unittest.TestCase):
    def test_removes_kernel_and_modules(self):
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._remove, _args(name="linux618", yes=True), FakeKernels()
        )
        self.assertEqual(code, 0)
        pamac_run.assert_called_once_with(
            [
                "remove",
                "--no-orphans",
                "linux618",
                "linux618-headers",
                "linux618-nvidia",
            ]
        )

    def test_invalid_name_is_a_usage_error(self):
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._remove, _args(name="--root=/tmp", yes=True), FakeKernels()
        )
        self.assertEqual(code, 2)
        pamac_run.assert_not_called()

    def test_never_the_running_kernel(self):
        for certain in (True, False):
            code, _out, err, pamac_run, _e = _run(
                kernel_cli._remove,
                _args(name="linux-big", yes=True),
                FakeKernels(certain=certain),
            )
            with self.subTest(certain=certain):
                self.assertEqual(code, 1)
                self.assertIn(RunningKernel("linux-big", certain).refusal, err)
                pamac_run.assert_not_called()

    def test_kernel_metapackage_is_no_kernel(self):
        manager = FakeKernels()
        manager.installed = [k for k in manager.installed if k["name"] != "linux-big"]
        for name in ("linux-big", "linux-big-lts"):
            code, _out, err, pamac_run, _e = _run(
                kernel_cli._remove, _args(name=name, yes=True), manager
            )
            with self.subTest(name=name):
                self.assertEqual(code, 1)
                self.assertIn(name, err)
                pamac_run.assert_not_called()

    def test_never_the_only_kernel(self):
        manager = FakeKernels()
        manager.installed = [
            {"name": "linux618", "version": "6.18.55-1", "installed": True},
            {"name": "linux-big", "version": "7.2.11-1", "installed": True},
        ]
        manager.get_running_kernel_package = lambda: "6.9.0-custom"
        manager.installed.pop(1)
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._remove, _args(name="linux618", yes=True), manager
        )
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()

    def test_hand_built_kernel_is_no_spare(self):
        manager = FakeKernels()
        manager.installed = [
            {"name": "linux618", "version": "6.18.55-1", "installed": True},
            {"name": "6.9.0-custom", "installed": True, "source": "manual"},
        ]
        manager.get_running_kernel_package = lambda: "6.9.0-custom"
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._remove, _args(name="linux618", yes=True), manager
        )
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()

    def test_pamac_failure_is_reported(self):
        code, _out, err, _pamac, _e = _run(
            kernel_cli._remove,
            _args(name="linux618", yes=True),
            FakeKernels(),
            pamac_code=1,
        )
        self.assertEqual(code, 1)
        self.assertIn("exit code 1", err)

    def test_not_a_manual_kernel(self):
        code, _out, _err, pamac_run, _e = _run(
            kernel_cli._remove, _args(name="6.9.0-custom", yes=True), FakeKernels()
        )
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()

    def test_default_answer_is_no(self):
        with patch("builtins.input", return_value=""):
            code, _out, _err, pamac_run, _e = _run(
                kernel_cli._remove,
                _args(name="linux618"),
                FakeKernels(),
                stdin_tty=True,
            )
        self.assertEqual(code, 1)
        pamac_run.assert_not_called()


class TestCommandLine(unittest.TestCase):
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

    def test_gpu_actions_that_change_the_system_elevate(self):
        args = argparse.Namespace(
            gpu_action="configure", argv=["gpu", "configure"], root=None, pmconfig=None
        )
        with (
            patch.object(privileged, "is_root", return_value=False),
            patch.object(privileged, "elevate", return_value=77) as elevate,
        ):
            self.assertEqual(gpu_cli.run(args), 77)
        elevate.assert_called_once_with(["gpu", "configure"])


class TestTerm(unittest.TestCase):
    def test_work_goes_on_when_the_reader_is_gone(self):
        """Guards: recovery: an interface that closed must not stop a set-up
        halfway through its system files."""
        read_end, write_end = os.pipe()
        os.close(read_end)
        with open(write_end, "w", encoding="utf-8") as output, redirect_stdout(output):
            term.show("Wrote /etc/modprobe.d/x.conf")
            term.show("Wrote /etc/modprobe.d/y.conf")

    def tearDown(self):
        term.set_mode("auto")

    def test_plain_unless_asked(self):
        term.set_mode("never")
        self.assertEqual(term.style("x", "bold"), "x")
        term.set_mode("always")
        self.assertEqual(term.style("x", "bold", "red"), "\033[1;31mx\033[0m")

    def test_no_color_environment(self):
        stream = io.StringIO()
        stream.isatty = lambda: True
        with patch.dict(term.os.environ, {"NO_COLOR": "1"}):
            self.assertFalse(term.enabled(stream))
        with patch.dict(term.os.environ, {"NO_COLOR": "", "TERM": "xterm"}):
            self.assertTrue(term.enabled(stream))

    def test_width_ignores_escapes_and_counts_wide_characters(self):
        term.set_mode("always")
        self.assertEqual(term.width(term.bold("abc")), 3)
        self.assertEqual(term.width("内核"), 4)

    def test_table_aligns_styled_and_wide_cells(self):
        term.set_mode("always")
        first, second = term.table([[term.bold("a"), "x"], ["内核", "y"]]).splitlines()
        self.assertEqual(
            term.width(first[: first.index("x")]),
            term.width(second[: second.index("y")]),
        )


if __name__ == "__main__":
    unittest.main()


def _pot_msgids(path: Path) -> list[str]:
    """msgids of a .po/.pot file (the header's empty one excluded)."""
    import ast

    msgids, current, collecting = [], None, False
    for line in path.read_text(encoding="utf-8").splitlines() + [""]:
        if line.startswith("msgid "):
            current, collecting = ast.literal_eval(line[6:]), True
        elif collecting and line.startswith('"'):
            current += ast.literal_eval(line)
        else:
            if collecting and current:
                msgids.append(current)
            collecting = False
    return msgids


class TestTranslations(unittest.TestCase):
    LOCALE = REPO_ROOT / "locale"
    POT = LOCALE / "big-driver-manager-cli.pot"

    def test_big_drivers_is_the_same_program(self):
        link = REPO_ROOT / "usr" / "bin" / "big-drivers"
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.readlink(), Path("big-driver-manager-cli"))

    def test_every_catalog_is_complete_compiled_and_keeps_placeholders(self):
        import gettext
        import re

        placeholder = re.compile(r"\{[a-z_]*\}|%\([a-z_]+\)[sr]|%s")
        msgids = _pot_msgids(self.POT)
        self.assertGreater(len(msgids), 100)
        catalogs = sorted(self.LOCALE.glob("*.po"))
        self.assertGreaterEqual(len(catalogs), 29)
        for po in catalogs:
            mo = (
                REPO_ROOT
                / "usr/share/locale"
                / po.stem
                / "LC_MESSAGES/big-driver-manager-cli.mo"
            )
            with self.subTest(language=po.stem), mo.open("rb") as handle:
                catalog = gettext.GNUTranslations(handle)._catalog
                missing = [m for m in msgids if not catalog.get(m)]
                self.assertEqual(missing, [], "untranslated or .mo not rebuilt")
                for msgid in msgids:
                    self.assertEqual(
                        sorted(placeholder.findall(catalog[msgid])),
                        sorted(placeholder.findall(msgid)),
                        msgid,
                    )

    def test_polkit_prompt_is_translated(self):
        policy = (
            REPO_ROOT
            / "usr/share/polkit-1/actions/br.com.biglinux.drivermanager.cli.policy"
        ).read_text(encoding="utf-8")
        for language in ("pt_BR", "de", "ja"):
            self.assertIn(f'<message xml:lang="{language}">', policy)
