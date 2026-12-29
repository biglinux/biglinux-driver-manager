"""core.gpu_cli: what each gpu action refuses, and which one runs."""

import argparse
import os
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    gpu_cli,
    gpu_fallback,
    gpu_install,
    gpu_mode,
    gpu_plan,
    gpu_report,
    gpu_setup,
    pacman,
    pci,
    privileged,
    running_system,
    target_root,
    term,
)
from core.pci import PciDevice
from core.subprocess_env import CommandError
from gpu_fakes import VGA


class TestPrivilegedEntry(unittest.TestCase):
    """What gpu_cli.run refuses before an action runs, whoever calls it."""

    ACTIONS = (
        (gpu_install, "install_with_pacman"),
        (gpu_install, "plan_from_options"),
        (gpu_install, "remove"),
        (gpu_setup, "apply_mode"),
    )

    def _run(self, root_user: bool, **fields):
        args = argparse.Namespace(
            json=False, argv=None, root=None, pmconfig=None, no_load=False
        )
        vars(args).update(fields)
        called = []

        def action(name):
            return lambda *_args: called.append(name) or 0

        with ExitStack() as patches:
            for owner, name in self.ACTIONS:
                patches.enter_context(patch.object(owner, name, action(name)))
            patches.enter_context(
                patch.dict(gpu_cli.ROOT_ONLY, {n: action(n) for n in gpu_cli.ROOT_ONLY})
            )
            patches.enter_context(
                patch.object(privileged, "is_root", return_value=root_user)
            )
            elevate = patches.enter_context(
                patch.object(privileged, "elevate", return_value=77)
            )
            code = gpu_cli.run(args)
        return code, called, elevate.called

    def test_user_tree_refused_before_action(self):
        with TemporaryDirectory() as user_tree:  # owned by the user running the tests
            for action, extra in (
                ("install", {}),
                ("plan", {}),
                ("mode", {"mode": "hybrid"}),
            ):
                for target in (
                    {"root": Path(user_tree)},
                    {"pmconfig": Path(user_tree) / "pacman.conf"},
                ):
                    with self.subTest(action=action, target=target):
                        code, called, elevated = self._run(
                            True, gpu_action=action, **extra, **target
                        )
                        self.assertEqual(code, term.EXIT_USAGE)
                        self.assertEqual(called, [])
                        self.assertFalse(elevated)

    def test_unit_actions_need_root(self):
        """Guards: security refusal: they never ask for a password either."""
        for action in ("boot", "display-check", "display-failed", "enable-modeset"):
            with self.subTest(action=action):
                self.assertEqual(self._run(True, gpu_action=action)[1], [action])
                code, called, elevated = self._run(False, gpu_action=action)
                self.assertEqual(code, term.EXIT_NOT_ROOT)
                self.assertEqual(called, [])
                self.assertFalse(elevated)


class TestActions(unittest.TestCase):
    def test_only_live_media_keep_pacman(self):
        for live, root, expected in (
            (False, None, "_install_with_pamac"),
            (True, None, "_install"),
        ):
            args = argparse.Namespace(
                gpu_action="install",
                argv=["gpu", "install"],
                root=root,
                pmconfig=None,
                no_load=False,
            )
            with (
                TemporaryDirectory() as t,
                patch.object(
                    running_system, "LIVE_MARKER", Path(t) / ("x" if live else "-")
                ),
                patch.object(privileged, "is_root", return_value=True),
                patch.object(
                    gpu_install, "install_with_pamac", return_value=0
                ) as pamac_run,
                patch.object(
                    gpu_install, "install_with_pacman", return_value=0
                ) as pacman,
            ):
                if live:
                    (Path(t) / "x").touch()
                gpu_cli.run(args)
            with self.subTest(live=live):
                called = {"_install_with_pamac": pamac_run, "_install": pacman}
                called.pop(expected).assert_called_once()
                called.popitem()[1].assert_not_called()

    def test_redirected_install_keeps_pacman(self):
        for root, pmconfig in (
            (Path("/mnt"), None),
            (None, Path("/opt/mhwd/pacman-mhwd.conf")),
        ):
            args = argparse.Namespace(
                gpu_action="install",
                argv=["gpu", "install"],
                root=root,
                pmconfig=pmconfig,
                no_load=False,
            )
            with (
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(privileged, "is_root", return_value=True),
                patch.object(target_root, "refusal", return_value=None),
                patch.object(
                    gpu_install, "install_with_pamac", return_value=0
                ) as pamac_run,
                patch.object(
                    gpu_install, "install_with_pacman", return_value=0
                ) as pacman,
            ):
                gpu_cli.run(args)
            with self.subTest(root=root, pmconfig=pmconfig):
                pacman.assert_called_once()
                pamac_run.assert_not_called()

    def test_unread_packages_are_no_answer(self):
        """pacman failing never reads as a computer without the NVIDIA driver."""
        card = PciDevice("0000:01:00.0", "10de", "28a0", VGA)
        for argv, root in (
            (["install", "--free"], False),
            (["install", "--no-load"], True),
            (["remove"], False),
            (["configure"], True),
            (["status", "--json"], False),
            (["plan"], False),
            (["boot"], True),
        ):
            parser = argparse.ArgumentParser()
            gpu_cli.add_parser(parser.add_subparsers())
            args = parser.parse_args(["gpu", *argv])
            with (
                self.subTest(argv=argv),
                patch.object(running_system, "LIVE_MARKER", Path("/nonexistent")),
                patch.object(privileged, "is_root", return_value=root),
                patch.object(pci, "scan_pci", return_value=[card]),
                patch.object(
                    pacman,
                    "installed_versions",
                    side_effect=CommandError("unread"),
                ),
                patch.object(gpu_fallback, "undriven_nvidia", return_value=[card]),
                patch.object(gpu_mode, "read_mode", return_value="hybrid"),
                patch.object(gpu_fallback, "hide_unused_nvidia_vulkan"),
                patch.object(gpu_install, "plan_from_options") as plan,
                patch.object(gpu_plan, "build_plan") as configured,
                patch.object(gpu_setup, "clean_up_nvidia") as clean_up,
                patch.object(gpu_fallback, "fall_back") as fall_back,
                patch.object(term, "show") as shown,
                patch.object(term, "show_error") as error,
            ):
                try:
                    code = gpu_cli.run(args)
                    error.assert_called_once_with("unread")
                except CommandError:  # the executable prints it and exits 1
                    code = term.EXIT_FAILED
                self.assertEqual(code, term.EXIT_FAILED)
                for call in (plan, configured, clean_up, fall_back, shown):
                    call.assert_not_called()

    def test_changing_gpu_actions_elevate(self):
        args = argparse.Namespace(
            gpu_action="configure", argv=["gpu", "configure"], root=None, pmconfig=None
        )
        with (
            patch.object(privileged, "is_root", return_value=False),
            patch.object(privileged, "elevate", return_value=77) as elevate,
        ):
            self.assertEqual(gpu_cli.run(args), 77)
        elevate.assert_called_once_with(["gpu", "configure"])

    def test_fallback_hidden_while_nvidia_works(self):
        info = {
            "mode": "hybrid",
            "nvidia_fallback": None,
            "nvidia_fallback_persisted": "no login screen appeared",
            "hybrid": True,
            "nvidia": True,
            "nvidia_driver": "580xx",
        }
        for in_use, shown in ((True, False), (False, True)):
            with patch.object(term, "show_note") as note:
                gpu_report.show_status({**info, "nvidia_in_use": in_use})
            warned = any(
                "no login screen appeared" in str(c) for c in note.call_args_list
            )
            self.assertEqual(warned, shown, in_use)


class TestPackageHook(unittest.TestCase):
    def test_hook_leaves_our_own_switch_alone(self):
        # The pacman transactions of a switch carry the variable to the hook.
        with (
            patch.object(term, "show"),
            patch.object(term.subprocess, "run") as transaction,
        ):
            gpu_install._run_pacman(["pacman", "-Rn", "nvidia-utils"])
        environment = transaction.call_args.kwargs["env"]
        self.assertEqual(environment[gpu_install.SETUP_FOLLOWS], "1")
        args = argparse.Namespace(
            gpu_action="configure",
            no_load=True,
            guest_tools=False,
            root=None,
            pmconfig=None,
        )
        with (
            patch.dict(os.environ, {gpu_install.SETUP_FOLLOWS: "1"}),
            patch.object(privileged, "is_root", return_value=True),
            patch.object(gpu_setup, "configure") as configure,
        ):
            self.assertEqual(gpu_cli.run(args), 0)
        configure.assert_not_called()

    def test_hook_in_chroot_changes_nothing(self):
        # An image build scans the build host's cards, not the target's; a
        # chroot opened from live media (the installer) runs on the target.
        args = argparse.Namespace(
            gpu_action="configure",
            no_load=True,
            guest_tools=False,
            root=None,
            pmconfig=None,
        )
        cases = (
            # chroot, host is live media, configured
            (True, False, False),
            (False, False, True),
            (True, True, True),
        )
        for chroot, live_host, configured in cases:
            with (
                self.subTest(chroot=chroot, live_host=live_host),
                TemporaryDirectory() as t,
                patch.dict(os.environ, clear=False) as env,
                patch.object(privileged, "is_root", return_value=True),
                patch.object(running_system, "in_chroot", return_value=chroot),
                patch.object(running_system, "HOST_LIVE_MARKER", Path(t) / "livefs"),
                patch.object(gpu_setup, "configure", return_value=0) as configure,
            ):
                env.pop(gpu_install.SETUP_FOLLOWS, None)
                if live_host:
                    running_system.HOST_LIVE_MARKER.touch()
                self.assertEqual(gpu_cli.run(args), 0)
            self.assertEqual(configure.called, configured)

    def test_guest_tools_leave_the_driver_alone(self):
        """A nouveau fallback stays until the driver itself changes."""
        for chroot in (False, True):
            args = argparse.Namespace(
                gpu_action="configure",
                no_load=False,
                guest_tools=True,
                root=None,
                pmconfig=None,
            )
            with (
                self.subTest(chroot=chroot),
                patch.dict(os.environ, clear=False) as env,
                patch.object(privileged, "is_root", return_value=True),
                patch.object(running_system, "in_chroot", return_value=chroot),
                patch.object(running_system, "HOST_LIVE_MARKER", Path("/nonexistent")),
                patch.object(gpu_setup, "configure") as configure,
                patch.object(
                    gpu_setup, "enable_guest_services", return_value=0
                ) as enable,
            ):
                env.pop(gpu_install.SETUP_FOLLOWS, None)
                self.assertEqual(gpu_cli.run(args), 0)
                configure.assert_not_called()
                self.assertEqual(enable.called, not chroot)
