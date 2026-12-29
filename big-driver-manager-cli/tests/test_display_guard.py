"""The black screen guard: nouveau when the display never comes up."""

import argparse
import contextlib
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import (
    display_guard,
    gpu_fallback,
    gpu_install,
    gpu_plan,
    initramfs,
    kernel_packages,
    nvidia_branches,
    pacman,
    pci,
    running_system,
    safe_video,
    term,
)
from core.pci import PciDevice
from package_fakes import installed_list

VGA = 0x030000
ON_NVIDIA = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nvidia")]
SDDM_SETTINGS = "[General]\nGreeterEnvironment=LIBGL_ALWAYS_SOFTWARE=1\n"
ON_NOUVEAU = [PciDevice("0000:01:00.0", "10de", "28a0", VGA, driver="nouveau")]
# NVIDIA unloaded and nouveau never bound (a failed probe).
UNBOUND = [PciDevice("0000:01:00.0", "10de", "28a0", VGA)]
INTEL = PciDevice("0000:00:02.0", "8086", "a7a0", VGA, driver="i915")


def _leave_fallback_state(root: Path) -> None:
    """The files an earlier nouveau fallback and the safe-video memory leave."""
    for relative in (
        gpu_fallback.PERSIST_MODPROBE,
        gpu_fallback.PERSIST_MODULES_LOAD,
        gpu_fallback.PERSIST_REASON,
        *safe_video.REMEMBERED,
    ):
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_text("earlier\n")


class TestHelpers(unittest.TestCase):
    def test_remote_sessions_are_no_screen(self):
        ssh = {"Type": "x11", "Class": "user", "State": "active", "Remote": "yes"}
        closing = {"Type": "x11", "Class": "user", "State": "closing", "Remote": "no"}
        self.assertFalse(display_guard.visible_session([ssh, closing]))
        self.assertFalse(display_guard.visible_session([]))

    def test_sddm_keeps_its_greeter_environment(self):
        # SDDM's order: /usr/lib/sddm/sddm.conf.d, then /etc/sddm.conf.d, each
        # sorted, then /etc/sddm.conf; the last GreeterEnvironment wins.
        with TemporaryDirectory() as t:
            root = Path(t)
            for relative, text in (
                ("usr/lib/sddm/sddm.conf.d/a.conf", "GreeterEnvironment=OLD=1\n"),
                (
                    "usr/lib/sddm/sddm.conf.d/b.conf",
                    (
                        "[General]\n"
                        "GreeterEnvironment=QT_WAYLAND_SHELL_INTEGRATION=layer-shell, "
                        "LIBGL_ALWAYS_SOFTWARE=0 # comment\n"
                        "[Wayland]\nGreeterEnvironment=WRONG=1\n"
                    ),
                ),
                (
                    "etc/sddm.conf.d/10-wayland.conf",
                    "[Theme]\n# coment\xe1rio\nCurrent=x\n",
                ),
                ("etc/sddm.conf.d/.hidden.conf", "GreeterEnvironment=HIDDEN=1\n"),
                # BigLinux's autologin, sorted before the link.
                ("etc/sddm.conf.d/zz-biglinux-autologin.conf", "[Autologin]\nUser=a\n"),
            ):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_bytes(text.encode("latin-1"))
            (root / "etc/sddm.conf.d" / safe_video.SDDM_LINK).write_text(
                "GreeterEnvironment=STALE=1\n"
            )
            config = safe_video.sddm_greeter_config(root)
            # Read after the link, sddm.conf's GreeterEnvironment would win.
            (root / "etc/sddm.conf").write_text("GreeterEnvironment=MINE=1\n")
            self.assertIsNone(safe_video.sddm_greeter_config(root))
        self.assertEqual(
            config.splitlines(),
            [
                "[General]",
                "GreeterEnvironment=QT_WAYLAND_SHELL_INTEGRATION=layer-shell,"
                + ",".join(safe_video.SETTINGS_TEXT.splitlines()),
            ],
        )

    def test_empty_sddm_value_clears_earlier(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            for relative, text in (
                (
                    "usr/lib/sddm/sddm.conf.d/a.conf",
                    "GreeterEnvironment=QT_SCALE_FACTOR=2\n",
                ),
                ("etc/sddm.conf.d/10-reset.conf", "[General]\nGreeterEnvironment=\n"),
            ):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text(text)
            config = safe_video.sddm_greeter_config(root)
        self.assertNotIn("QT_SCALE_FACTOR", config)

    def test_late_sddm_file_wins(self):
        with TemporaryDirectory() as t:
            late = Path(t) / "etc/sddm.conf.d/zzzz.conf"
            late.parent.mkdir(parents=True)
            late.write_text("[General]\nGreeterEnvironment=MINE=1\n")
            self.assertIsNone(safe_video.sddm_greeter_config(Path(t)))

    def test_session_counts_while_its_compositor_draws(self):
        def session(kind, role):
            return {
                "Type": kind,
                "Class": role,
                "State": "active",
                "Remote": "no",
                "User": "949",
            }

        for kind, role, drawing, shown in (
            # Plasma Login, GDM, SDDM on Wayland, greetd's BigLinux greeter.
            ("wayland", "greeter", True, True),
            ("wayland", "greeter", False, False),
            # Xorg draws as root; text shows on the console as it is, a
            # compositor greetd starts from a text session included.
            ("x11", "greeter", False, True),
            ("tty", "greeter", False, True),
            ("tty", "user", False, True),
            ("wayland", "user", False, True),
        ):
            with self.subTest(kind=kind, role=role, drawing=drawing):
                asked = []

                def draws(uid, drawing=drawing, asked=asked):
                    asked.append(uid)
                    return drawing

                self.assertEqual(
                    display_guard.visible_session([session(kind, role)], draws), shown
                )
                if asked:
                    self.assertEqual(asked, ["949"])

    def test_nvidia_in_use(self):
        self.assertTrue(gpu_fallback.nvidia_in_use(ON_NVIDIA))
        self.assertFalse(gpu_fallback.nvidia_in_use(ON_NOUVEAU))

    def test_clear_gives_the_driver_its_chance_again(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            _leave_fallback_state(root)
            self.assertEqual(gpu_fallback.persisted_reason(root), "earlier")
            self.assertEqual(len(gpu_fallback.clear_persisted(root)), 6)
            self.assertIsNone(gpu_fallback.persisted_reason(root))
            self.assertEqual(gpu_fallback.clear_persisted(root), [])


class TestDisplayFailed(unittest.TestCase):
    def _run(
        self,
        *,
        scans=ON_NVIDIA,
        uptime=60.0,
        display_manager="plasmalogin.service",
        software=False,
        sessions=(),
        sddm_settings=SDDM_SETTINGS,
        live=False,
        installed=frozenset({"nvidia-utils"}),
        no_x11_session=True,
        fell_back=None,
        after=None,
        recorded=None,
        rebuilt=True,
    ):
        """``fell_back``: what the nouveau fallback returns, None when it must
        not run; ``after``: the cards it leaves."""
        calls = []
        with TemporaryDirectory() as t:
            (Path(t) / display_manager).touch()
            if live:
                (Path(t) / "livefs-pkgs.txt").touch()
            (Path(t) / "display-manager.service").symlink_to(display_manager)
            vulkan = Path(t) / "nvidia-vulkan.env"
            self.vulkan_hidden = None

            def run(cmd):
                calls.append(cmd)
                if cmd[:2] == ["systemctl", "restart"]:
                    self.vulkan_hidden = vulkan.exists()
                return rebuilt or cmd[0] != "mkinitcpio"

            safe = Path(t) / "safe-video.env"
            if software:
                safe.write_text("earlier\n")
            with (
                patch.object(
                    display_guard,
                    "DISPLAY_MANAGER",
                    Path(t) / "display-manager.service",
                ),
                patch.object(safe_video, "SETTINGS", safe),
                patch.object(
                    display_guard,
                    "_logind_sessions",
                    return_value=None if sessions is None else list(sessions),
                ),
                patch.object(display_guard, "_drm_holders", return_value={}),
                patch.object(
                    safe_video, "sddm_greeter_config", return_value=sddm_settings
                ),
                patch.object(
                    running_system, "LIVE_MARKER", Path(t) / "livefs-pkgs.txt"
                ),
                patch.object(display_guard, "LOCK", Path(t) / "lock"),
                patch.object(display_guard, "_uptime", return_value=uptime),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list(installed),
                ),
                patch.object(
                    running_system, "no_x11_session", return_value=no_x11_session
                ),
                # A test may patch the record itself, around this call.
                patch.object(gpu_fallback, "recorded", return_value=recorded)
                if recorded
                else contextlib.nullcontext(),
                patch.object(gpu_fallback, "persist", return_value=[]) as persist,
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
                patch.object(gpu_fallback, "settle"),
                patch.object(term, "show_error"),
                patch.object(gpu_fallback, "fall_back", return_value=fell_back) as fb,
                patch.object(
                    pci,
                    "scan_pci",
                    side_effect=lambda: after if fb.called else scans,
                ),
                patch.object(gpu_fallback, "NVIDIA_VULKAN_ENV", vulkan),
                patch.object(gpu_fallback, "NVIDIA_ICD", Path(t)),
                patch.object(term, "run_shown", side_effect=run),
            ):
                code = display_guard.display_failed()
                self.owed = initramfs.REBUILD_OWED.exists()
            self.persisted = persist.called
            self.safe_video = safe.read_text() if safe.exists() else None
            sddm = safe.with_name("sddm.conf")
            self.sddm = sddm.read_text() if sddm.exists() else None
        if fell_back is None:
            fb.assert_not_called()  # the driver is never unloaded for a black screen
        return code, calls

    def test_software_first_for_every_gpu(self):
        for scans in (ON_NVIDIA, ON_NOUVEAU):
            with self.subTest(scans[0].driver):
                code, calls = self._run(scans=scans)
                self.assertEqual(code, 0)
                self.assertIn("LIBGL_ALWAYS_SOFTWARE=1\n", self.safe_video)
                self.assertEqual(
                    calls,
                    [
                        [str(display_guard.SAFE_VIDEO_VERSIONS), "remember"],
                        ["systemctl", "reset-failed", "display-manager.service"],
                        [
                            "systemctl",
                            "restart",
                            "--no-block",
                            "display-manager.service",
                        ],
                    ],
                )

    def test_software_rendering_once_per_boot(self):
        with patch.object(safe_video, "forget") as forget:
            code, calls = self._run(software=True)
        self.assertEqual((code, calls), (term.EXIT_FAILED, []))
        # Software failed too: the next boots try the hardware driver again.
        forget.assert_called_once_with(Path("/"))
        self.assertEqual(self.safe_video, "earlier\n")

    def test_a_session_up_by_the_time_of_the_lock_is_left_alone(self):
        user = {"Type": "wayland", "Class": "user", "State": "active", "Remote": "no"}
        self.assertEqual(self._run(sessions=[user]), (0, []))
        self.assertIsNone(self.safe_video)

    def test_logind_unreachable_never_acts(self):
        self.assertEqual(self._run(sessions=None), (0, []))
        self.assertIsNone(self.safe_video)

    def test_a_late_failure_is_not_the_drivers_start(self):
        self.assertEqual(self._run(uptime=3600), (0, []))

    def test_software_for_every_display_manager_reading_it(self):
        for display_manager in ("sddm.service", "gdm.service", "greetd.service"):
            with self.subTest(display_manager):
                code, _ = self._run(display_manager=display_manager)
                self.assertEqual(code, 0)
                self.assertIn("LIBGL_ALWAYS_SOFTWARE=1\n", self.safe_video)
                # SDDM's own file, written only for SDDM.
                sddm = display_manager == "sddm.service"
                self.assertEqual(self.sddm, SDDM_SETTINGS if sddm else None)

    def test_other_display_managers_blame_nvidia_alone(self):
        for scans, blamed in ((ON_NVIDIA, True), (ON_NOUVEAU, False)):
            with (
                self.subTest(scans[0].driver),
                patch.object(gpu_fallback, "recorded", return_value=None),
                patch.object(
                    display_guard, "_nouveau_fallback", return_value=0
                ) as nouveau,
            ):
                code, calls = self._run(scans=scans, display_manager="lightdm.service")
                self.assertEqual((code, calls), (0, []))
                self.assertIsNone(self.safe_video)
                self.assertEqual(nouveau.called, blamed)

    def test_470xx_without_x11_session_tries_nouveau_first(self):
        """No login screen starts on 470xx without an X11 session, in software
        or not: nouveau first; anything short of nouveau driving the card goes
        on exactly as for any other driver."""
        nvidia_470xx = frozenset({"nvidia-470xx-utils", "linux-big-nvidia-470xx"})
        restart = [
            ["systemctl", "reset-failed", "display-manager.service"],
            ["systemctl", "restart", "--no-block", "display-manager.service"],
        ]
        software = [[str(display_guard.SAFE_VIDEO_VERSIONS), "remember"], *restart]
        reload_nvidia = [["modprobe", "-r", "nouveau"], ["modprobe", "nvidia_drm"]]
        for name, kwargs, expected in (
            (
                "nouveau binds",
                {"fell_back": True, "after": ON_NOUVEAU},
                [*restart, ["mkinitcpio", "-P"]],
            ),
            (
                "nouveau does not bind",
                {"fell_back": True, "after": UNBOUND},
                [*reload_nvidia, *software],
            ),
            ("nouveau forbidden", {"fell_back": False}, software),
            ("tried this boot", {"recorded": "earlier"}, software),
            ("an X11 session", {"no_x11_session": False}, software),
            ("nouveau already", {"scans": ON_NOUVEAU}, software),
        ):
            with self.subTest(name):
                kwargs.setdefault("installed", nvidia_470xx)
                code, calls = self._run(**kwargs)
                self.assertEqual((code, calls), (0, expected))
                bound = kwargs.get("after") is ON_NOUVEAU
                self.assertEqual(self.safe_video is None, bound)
                self.assertEqual(self.persisted, bound)
                # The restarted login screen reads it as it starts.
                self.assertEqual(self.vulkan_hidden, bound)

    def test_failed_initramfs_after_nouveau_first_is_owed(self):
        code, _calls = self._run(
            installed=frozenset({"nvidia-470xx-utils"}),
            fell_back=True,
            after=ON_NOUVEAU,
            rebuilt=False,
        )
        self.assertEqual((code, self.owed), (0, True))

    def test_sddm_late_settings_refused(self):
        code, calls = self._run(display_manager="sddm.service", sddm_settings=None)
        self.assertEqual((code, calls), (term.EXIT_FAILED, []))
        self.assertIsNone(self.safe_video)

    def test_live_media_never_remember_safe_video(self):
        code, calls = self._run(live=True)
        self.assertEqual(code, 0)
        self.assertNotIn([str(display_guard.SAFE_VIDEO_VERSIONS), "remember"], calls)

    def test_nouveau_once_per_boot(self):
        with (
            patch.object(gpu_fallback, "recorded", return_value="earlier"),
            patch.object(display_guard, "_nouveau_fallback", return_value=0) as nouveau,
        ):
            code, calls = self._run(display_manager="lightdm.service")
        self.assertEqual((code, calls), (0, []))
        nouveau.assert_not_called()


class TestNouveauFallback(unittest.TestCase):
    """LightDM and the display managers that do not read the software settings."""

    def _run(
        self,
        *,
        switched,
        live=False,
        persisted=None,
        rebuilt=True,
        fell_back=True,
        after=None,
        connector="connected",
        blocked=False,
        owed=False,
    ):
        """``after``: the cards the fallback leaves, by ``switched`` when None;
        ``connector``: the integrated GPU's; ``blocked``: a block an earlier
        boot kept is lifted when asked."""
        calls = []

        def run(cmd):
            calls.append(cmd)
            return rebuilt or cmd[0] != "mkinitcpio"

        with TemporaryDirectory() as t:
            vulkan = Path(t) / "nvidia-vulkan.env"
            self.vulkan_hidden = None

            def restart_display_manager():
                self.vulkan_hidden = vulkan.exists()

            marker = Path(t) / "livefs-pkgs.txt"
            if live:
                marker.touch()
            port = Path(t) / INTEL.slot / "drm/card1/card1-HDMI-A-1"
            port.mkdir(parents=True)
            (port / "status").write_text(connector + "\n")
            if owed:
                (Path(t) / "owed").touch()

            def clear_persisted(_root):
                calls.append(["lift"])
                self.marked_first = (Path(t) / "owed").exists()
                return []

            with (
                patch.object(running_system, "LIVE_MARKER", marker),
                patch.object(gpu_fallback, "PCI_DEVICES", Path(t)),
                patch.object(gpu_fallback, "persisted_reason", return_value=persisted),
                patch.object(
                    gpu_fallback,
                    "PERSIST_MODPROBE",
                    str(Path(t) / ("." if blocked else "no-block")),
                ),
                patch.object(
                    gpu_fallback, "persist", return_value=["persisted"]
                ) as persist,
                patch.object(
                    gpu_fallback,
                    "clear_persisted",
                    side_effect=clear_persisted if blocked else lambda _root: [],
                ),
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
                patch.object(gpu_fallback, "fall_back", return_value=fell_back),
                patch.object(
                    pci,
                    "scan_pci",
                    return_value=after or (ON_NOUVEAU if switched else ON_NVIDIA),
                ),
                patch.object(gpu_fallback, "settle"),
                patch.object(gpu_fallback, "NVIDIA_VULKAN_ENV", vulkan),
                patch.object(gpu_fallback, "NVIDIA_ICD", Path(t)),
                patch.object(
                    display_guard,
                    "_restart_display_manager",
                    side_effect=restart_display_manager,
                ) as restart,
                patch.object(term, "run_shown", side_effect=run),
            ):
                code = display_guard._nouveau_fallback("no login screen")
                self.owed = initramfs.REBUILD_OWED.exists()
        return code, calls, persist.called, restart.called

    def test_switch_restarts_and_persists(self):
        code, calls, persisted, restarted = self._run(switched=True)
        self.assertEqual((code, persisted, restarted), (0, True, True))
        self.assertTrue(self.vulkan_hidden)
        self.assertEqual(calls, [["mkinitcpio", "-P"]])

    def test_unbound_nouveau_gives_nvidia_back(self):
        """Guards: recovery: a kept block would leave NVIDIA out of every later
        boot of a card nouveau does not drive, and refuses the modprobe."""
        reload_nvidia = [["modprobe", "-r", "nouveau"], ["modprobe", "nvidia_drm"]]
        for cards, live, blocked in (
            (UNBOUND, False, False),
            (UNBOUND, True, False),
            (UNBOUND, False, True),
            ([INTEL, *UNBOUND], False, False),  # no monitor on it
        ):
            with self.subTest(cards=len(cards), live=live, blocked=blocked):
                code, calls, persisted, restarted = self._run(
                    switched=True,
                    after=cards,
                    live=live,
                    connector="disconnected",
                    blocked=blocked,
                )
                self.assertEqual(
                    (code, persisted, restarted), (term.EXIT_FAILED, False, False)
                )
                self.assertEqual(calls, [["lift"]] * blocked + reload_nvidia)
                self.assertEqual(self.owed, blocked)
                if blocked:
                    self.assertTrue(self.marked_first)

    def test_unbound_nouveau_leaves_the_screen_to_another_card(self):
        for live, rebuilds in ((False, [["mkinitcpio", "-P"]]), (True, [])):
            with self.subTest(live=live):
                code, calls, persisted, restarted = self._run(
                    switched=True, after=[INTEL, *UNBOUND], live=live
                )
                self.assertEqual((code, calls), (0, rebuilds))
                self.assertEqual((persisted, restarted), (not live, True))
                self.assertTrue(self.vulkan_hidden)

    def test_live_switch_persists_nothing(self):
        code, calls, persisted, restarted = self._run(switched=True, live=True)
        self.assertEqual((code, calls, persisted, restarted), (0, [], False, True))
        self.assertTrue(self.vulkan_hidden)

    def test_stuck_once_reboots_once(self):
        code, calls, _, restarted = self._run(switched=False)
        self.assertEqual(code, 0)
        self.assertEqual(calls, [["mkinitcpio", "-P"], ["systemctl", "reboot"]])
        self.assertFalse(restarted)

    def test_stuck_again_reboots_only_after_an_owed_rebuild(self):
        """Guards: recovery: an owed rebuild is why NVIDIA still came up; once
        it is done, a restart that changes nothing would loop."""
        rebuild, reboot = ["mkinitcpio", "-P"], ["systemctl", "reboot"]
        for owed, rebuilt, code, commands, owed_after in (
            (False, True, term.EXIT_FAILED, [], False),
            (True, True, term.EXIT_OK, [rebuild, reboot], False),
            (True, False, term.EXIT_FAILED, [rebuild], True),
        ):
            with self.subTest(owed=owed, rebuilt=rebuilt):
                result, calls, _, _ = self._run(
                    switched=False,
                    persisted="earlier",
                    owed=owed,
                    rebuilt=rebuilt,
                )
                self.assertEqual((result, calls), (code, commands))
                self.assertEqual(self.owed, owed_after)

    def test_failed_initramfs_blocks_reboot(self):
        code, calls, _, _ = self._run(switched=False, rebuilt=False)
        self.assertEqual(code, term.EXIT_FAILED)
        self.assertNotIn(["systemctl", "reboot"], calls)
        self.assertTrue(self.owed)

    def test_failed_initramfs_after_the_switch_is_owed(self):
        code, _calls, _, restarted = self._run(switched=True, rebuilt=False)
        self.assertEqual((code, restarted, self.owed), (0, True, True))

    def test_live_session_never_reboots(self):
        code, calls, persisted, _ = self._run(switched=False, live=True)
        self.assertEqual((code, calls, persisted), (term.EXIT_FAILED, [], False))

    def test_nouveau_forbidden_stops_there(self):
        code, calls, persisted, restarted = self._run(switched=True, fell_back=False)
        self.assertEqual(
            (code, calls, persisted, restarted), (term.EXIT_FAILED, [], False, False)
        )


class TestDisplayCheck(unittest.TestCase):
    def test_failed_logind_query_never_acts(self):
        with (
            patch.object(display_guard, "_logind_sessions", return_value=None),
            patch.object(display_guard, "DISPLAY_TIMEOUT", 0),
        ):
            self.assertIsNone(display_guard._wait_for_display())

    def test_any_gpu_waits_for_a_login_screen(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "active",
            "Remote": "no",
            "Name": "plasmalogin",
            "User": "949",
        }
        with (
            patch.object(pci, "scan_pci", return_value=ON_NOUVEAU),
            patch.object(display_guard, "_logind_sessions", return_value=[greeter]),
            patch.object(display_guard, "_drm_holders", return_value={"949": {1336}}),
            patch.object(display_guard, "DISPLAY_POLL", 0.01),
            patch.object(display_guard, "display_failed") as failed,
        ):
            self.assertEqual(display_guard.display_check(), 0)
        failed.assert_not_called()

    def test_compositor_crash_loop_is_no_login_screen(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "active",
            "Remote": "no",
            "User": "949",
        }
        restarted = ({"949": {pid}} for pid in range(1000, 2000))
        with (
            patch.object(display_guard, "_logind_sessions", return_value=[greeter]),
            patch.object(
                display_guard, "_drm_holders", side_effect=lambda: next(restarted)
            ),
            patch.object(display_guard, "GREETER_GRACE", 0.03),
            patch.object(display_guard, "DISPLAY_POLL", 0.01),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(display_guard, "display_failed", return_value=0) as failed,
        ):
            display_guard.display_check()
        self.assertIn("compositor", failed.call_args.args[0])

    def test_session_crash_loop_is_no_session(self):
        def autologin():
            for number in range(1000):
                yield [{"Type": "wayland", "Class": "user", "State": "active",
                        "Remote": "no", "Id": str(number)}]  # fmt: skip

        sessions = autologin()
        with (
            patch.object(
                display_guard, "_logind_sessions", side_effect=lambda: next(sessions)
            ),
            patch.object(display_guard, "_drm_holders", return_value={}),
            patch.object(display_guard, "DISPLAY_TIMEOUT", 0.05),
            patch.object(display_guard, "DISPLAY_POLL", 0.01),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(display_guard, "display_failed", return_value=0) as failed,
        ):
            display_guard.display_check()
        self.assertIn("no login screen", failed.call_args.args[0])

    def test_drm_holders_by_real_uid(self):
        with TemporaryDirectory() as t:
            proc = Path(t)
            for pid, uid, target, name in (
                (1336, 949, "/dev/dri/card0", b"kwin_wayland"),  # a compositor
                (862, 0, "/dev/dri/card0", b"systemd-logind"),
                (2000, 1000, "/dev/dri/renderD128", b"client"),
                # Any user can give a process a name that is not UTF-8.
                (2100, 1000, "/dev/dri/card1", b"x\xff\xfe"),
            ):
                (proc / str(pid) / "fd").mkdir(parents=True)
                (proc / str(pid) / "status").write_bytes(
                    b"Name:\t%s\nUid:\t%d\t%d\t%d\t%d\n" % (name, uid, uid, uid, uid)
                )
                (proc / str(pid) / "fd" / "3").symlink_to(target)
            (proc / "self").mkdir()
            with patch.object(display_guard, "PROC", proc):
                self.assertEqual(
                    display_guard._drm_holders(), {"949": {1336}, "1000": {2100}}
                )

    def test_latin1_cmdline_is_read(self):
        with TemporaryDirectory() as t:
            cmdline = Path(t) / "cmdline"
            cmdline.write_bytes(b"quiet module_blacklist=nvidia title=\xe9t\xe9\n")
            self.assertIn(
                "module_blacklist=nvidia", running_system.cmdline_args(cmdline)
            )

    def test_greeter_without_its_compositor_fails_after_the_grace(self):
        greeter = {
            "Type": "wayland",
            "Class": "greeter",
            "State": "active",
            "Remote": "no",
            "Name": "plasmalogin",
        }
        with (
            patch.object(display_guard, "_logind_sessions", return_value=[greeter]),
            patch.object(display_guard, "_drm_holders", return_value={}),
            patch.object(display_guard, "GREETER_GRACE", 0.03),
            patch.object(display_guard, "DISPLAY_POLL", 0.01),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(display_guard, "display_failed", return_value=0) as failed,
        ):
            display_guard.display_check()
        self.assertIn("compositor", failed.call_args.args[0])

    def test_one_failure_without_nouveau_is_the_last(self):
        with (
            patch.object(
                display_guard, "_wait_for_display", side_effect=["first", "second"]
            ),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(display_guard, "display_failed", return_value=0) as failed,
        ):
            display_guard.display_check()
        self.assertEqual(failed.call_count, 1)

    def test_session_found(self):
        session = {
            "Type": "wayland",
            "Class": "user",
            "State": "online",
            "Remote": "no",
        }
        with (
            patch.object(pci, "scan_pci", return_value=ON_NVIDIA),
            patch.object(display_guard, "_logind_sessions", return_value=[session]),
            patch.object(display_guard, "_drm_holders", return_value={}),
            patch.object(display_guard, "DISPLAY_POLL", 0.01),
            patch.object(display_guard, "display_failed") as failed,
        ):
            self.assertEqual(display_guard.display_check(), 0)
        failed.assert_not_called()

    def test_nothing_appears_in_time(self):
        with (
            patch.object(pci, "scan_pci", return_value=ON_NVIDIA),
            patch.object(display_guard, "_logind_sessions", return_value=[]),
            patch.object(display_guard, "_drm_holders", return_value={}),
            patch.object(display_guard, "DISPLAY_TIMEOUT", 0.05),
            patch.object(display_guard, "DISPLAY_POLL", 0.01),
            patch.object(gpu_fallback, "recorded", return_value=None),
            patch.object(display_guard, "display_failed", return_value=0) as failed,
        ):
            display_guard.display_check()
        self.assertIn("no login screen", failed.call_args.args[0])


class TestInstallClearsTheFallback(unittest.TestCase):
    def test_installing_nvidia_again_clears_the_persisted_fallback(self):

        plan = gpu_plan.GpuPlan(
            install=["nvidia-utils"],
            nvidia=nvidia_branches.NvidiaChoice(branch="current"),
        )
        with TemporaryDirectory() as t:
            root = Path(t)
            for relative in ("etc", "usr", "usr/bin", "usr/lib"):
                (root / relative).mkdir(parents=True, exist_ok=True)
            _leave_fallback_state(root)
            args = argparse.Namespace(root=root, pmconfig=None)
            with (
                patch.object(gpu_install, "plan_from_options", return_value=plan),
                patch.object(
                    pacman,
                    "installed_versions",
                    return_value=installed_list({"mesa"}),
                ),
                patch.object(kernel_packages, "installed_kernels", return_value=[]),
                patch.object(subprocess, "run") as run,
            ):
                run.return_value.returncode = 0
                self.assertEqual(gpu_install.install_with_pacman(args), 0)
            self.assertIsNone(gpu_fallback.persisted_reason(root))


if __name__ == "__main__":
    unittest.main()
