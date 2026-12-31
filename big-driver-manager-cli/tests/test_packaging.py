"""Units, hooks and the mhwd compatibility kept while mhwd is still around."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

from core import display_guard, gpu_fallback, safe_video
from core.gpu_plan import VM_GUESTS
from core.nvidia_branches import BRANCHES

ROOT = Path(__file__).resolve().parent.parent
UNITS = ROOT / "usr/lib/systemd/system"
HOOKS = ROOT / "usr/share/libalpm/hooks"
COMPAT = ROOT / "usr/share/libalpm/scripts/big-driver-manager-mhwd-compat"
# The installed path: each test runs with another.
VULKAN_ENV = gpu_fallback.NVIDIA_VULKAN_ENV


class TestUnits(unittest.TestCase):
    def test_live_service_yields_to_mhwd_live(self):
        unit = (UNITS / "big-driver-manager-live.service").read_text()
        self.assertIn("ConditionPathExists=/livefs-pkgs.txt", unit)
        self.assertIn("ConditionPathExists=!/usr/bin/mhwd", unit)
        self.assertIn("--from-cmdline --pmconfig /opt/mhwd/pacman-mhwd.conf", unit)
        self.assertIn(
            "BindReadOnlyPaths=-/usr/lib/biglinux-livecd/shims/mkinitcpio", unit
        )

    def test_gpu_service_runs_before_logins(self):
        unit = (UNITS / "big-driver-manager-gpu.service").read_text()
        self.assertIn(
            "\nBefore=display-manager.service systemd-user-sessions.service\n", unit
        )
        self.assertIn("ExecStart=/usr/bin/big-driver-manager-cli gpu boot", unit)
        # Only machines with an NVIDIA card make the display manager wait for it.
        self.assertIn("grep -qsx 0x10de /sys/bus/pci/devices/*/vendor", unit)


class TestMhwdGpuStandIn(unittest.TestCase):
    """nvidia-utils calls mhwd-gpu from its scripts, mhwd installed or not."""

    def _run(self, *args, mhwd=False):
        with TemporaryDirectory() as t:
            real = Path(t, "real")
            script = Path(t, "mhwd-gpu")
            text = (ROOT / "usr/local/bin/mhwd-gpu").read_text()
            script.write_text(text.replace("/usr/bin/mhwd-gpu", str(real)))
            script.chmod(0o755)
            if mhwd:
                real.write_text('#!/bin/sh\necho "real $*"\nexit 7\n')
                real.chmod(0o755)
            return subprocess.run(
                [script, *args], capture_output=True, text=True, check=False
            )

    def test_only_the_check_passes_without_mhwd(self):
        self.assertEqual(self._run("--check").returncode, 0)
        for args in ((), ("--setmod", "nvidia"), ("--check", "--status")):
            with self.subTest(args):
                self.assertEqual(self._run(*args).returncode, 1)

    def test_installed_mhwd_answers(self):
        done = self._run("--setmod", "nvidia", mhwd=True)
        self.assertEqual((done.returncode, done.stdout), (7, "real --setmod nvidia\n"))


class TestDisplayGuardUnits(unittest.TestCase):
    def test_graphical_target_reached_before_guard(self):
        unit = (UNITS / "big-driver-manager-display-check.service").read_text()
        self.assertIn("Type=simple", unit)
        self.assertIn("After=display-manager.service", unit)
        self.assertIn("gpu display-check", unit)

    def test_every_display_manager_reports_its_failure(self):
        for dm in ("gdm", "sddm", "greetd", "lightdm", "plasmalogin"):
            drop_in = (UNITS / f"{dm}.service.d/big-driver-manager.conf").read_text()
            self.assertIn(
                "OnFailure=big-driver-manager-display-failed.service", drop_in
            )
        failed = (UNITS / "big-driver-manager-display-failed.service").read_text()
        self.assertIn("gpu display-failed", failed)

    def test_remembered_safe_video_precedes_login_screens(self):
        for unit in display_guard.SAFE_VIDEO_DISPLAY_MANAGERS:
            with self.subTest(unit):
                drop_in = (UNITS / f"{unit}.d/big-driver-manager.conf").read_text()
                self.assertIn(
                    "ExecStartPre=-/usr/lib/big-driver-manager/safe-video-versions restore",
                    drop_in,
                )

    def test_user_sessions_read_safe_video(self):
        generator = (
            ROOT
            / "usr/lib/systemd/user-environment-generators/90-big-driver-manager-safe-video"
        ).read_text()
        self.assertIn(str(safe_video.SETTINGS), generator)
        self.assertIn(str(VULKAN_ENV), generator)
        notice = ROOT / (
            "usr/lib/systemd/user/graphical-session.target.wants/"
            "big-driver-manager-video-notice.service"
        )
        self.assertIn("video-notice", notice.read_text())
        # Never in a login screen's account, which logs in nobody.
        self.assertIn("ConditionUser=!@system", notice.read_text())
        self.assertIn(
            "ConditionEnvironment=!XDG_SESSION_CLASS=greeter", notice.read_text()
        )
        # The notice asks the core, which reads SAFE_VIDEO itself.
        script = (ROOT / "usr/share/big-driver-manager-cli/video-notice").read_text()
        self.assertIn("big-driver-manager-cli gpu problem", script)

    def test_sddm_reads_the_safe_video_settings(self):
        link = ROOT / "etc/sddm.conf.d" / safe_video.SDDM_LINK
        self.assertEqual(link.readlink(), safe_video.SDDM_SETTINGS)
        # Xorg takes SDDM's own environment, and GNOME Shell its unit's.
        for drop_in in (
            UNITS / "sddm.service.d/big-driver-manager.conf",
            ROOT
            / "usr/lib/systemd/user/org.gnome.Shell@.service.d/big-driver-manager.conf",
        ):
            self.assertIn(
                f"EnvironmentFile=-{safe_video.SETTINGS}", drop_in.read_text()
            )

    def test_restarted_login_screens_hide_nvidia_vulkan(self):
        """nouveau can take the card after the greeter's user manager started,
        which then never runs the environment generator again."""
        user = ROOT / "usr/lib/systemd/user"
        for drop_in in (
            UNITS / "sddm.service.d",
            user / "org.gnome.Shell@.service.d",
            user / "plasma-login.service.d",
            user / "plasma-login-kwin_wayland.service.d",
            user / "plasma-wallpaper.service.d",
        ):
            with self.subTest(drop_in.name):
                self.assertIn(
                    f"EnvironmentFile=-{VULKAN_ENV}",
                    (drop_in / "big-driver-manager.conf").read_text(),
                )

    def test_seat_login_shells_read_safe_video(self):
        script = (ROOT / "etc/profile.d/big-driver-manager-safe-video.sh").read_text()
        with TemporaryDirectory() as t:
            settings = Path(t) / "safe-video.env"
            settings.write_text("# Written by test\n" + safe_video.SETTINGS_TEXT)
            profile = Path(t) / "profile.sh"
            profile.write_text(script.replace(str(safe_video.SETTINGS), str(settings)))

            def login(**env):
                return subprocess.run(
                    ["/bin/sh", "-c", '. "$0"; env; set', profile],
                    env={"PATH": "/usr/bin", **env},
                    capture_output=True,
                    check=True,
                    encoding="utf-8",
                ).stdout.splitlines()

            seat = login(XDG_SEAT="seat0")
            ssh = login(SSH_CONNECTION="10.0.0.1 1 10.0.0.2 22")
        for setting in safe_video.SETTINGS_TEXT.splitlines():
            self.assertIn(setting, seat)
            self.assertNotIn(setting, ssh)
        self.assertFalse([line for line in seat if line.startswith("setting=")])

    def test_install_hook_enables_the_guard(self):
        hook = (ROOT.parent / "pkgbuild/big-driver-manager-cli.install").read_text()
        self.assertIn("big-driver-manager-display-check.service", hook)


class TestCleanupOnRemoval(unittest.TestCase):
    def test_removal_hook_ignores_replacement(self):
        hook = (HOOKS / "zz-big-driver-manager-cleanup.hook").read_text()
        # Path, not Package: a successor shipping the path is an upgrade.
        self.assertIn("Type = Path", hook)
        self.assertIn("Operation = Remove", hook)
        self.assertIn("When = PreTransaction", hook)
        # Drop-ins left naming deleted scripts would break the login screen.
        self.assertIn("AbortOnFail", hook.splitlines())
        # The target never moves: it is the script the hook runs.
        target = hook.split("Target = ", 1)[1].split()[0]
        script = hook.split("Exec = ", 1)[1].split()[0]
        self.assertEqual("/" + target, script)
        self.assertTrue(os.access(ROOT / target, os.X_OK))


class TestGraphicsHooks(unittest.TestCase):
    def test_driver_changes_set_up_the_files(self):
        hook = (HOOKS / "big-driver-manager-nvidia.hook").read_text()
        for line in (
            "Type = Package",
            "Operation = Install",
            "When = PostTransaction",
            "Exec = /usr/bin/big-driver-manager-cli gpu configure --no-load",
        ):
            self.assertIn(line, hook)
        # An upgrade keeps the files and a persisted nouveau fallback.
        self.assertNotIn("Operation = Upgrade", hook)
        self.assertIn("Operation = Remove", hook)
        for branch in BRANCHES.values():
            self.assertIn(f"Target = {branch.utils[0]}\n", hook)
        # mhwd's settings leave nouveau blacklisted when nvidia-eol replaces these.
        self.assertIn(
            "Operation = Remove\n"
            "Target = nvidia-390xx-utils\n"
            "Target = nvidia-470xx-utils\n",
            hook,
        )

    def test_guest_tools_enable_their_services(self):
        hook = (HOOKS / "big-driver-manager-guest-tools.hook").read_text()
        for line in (
            "Type = Package",
            "Operation = Install",
            "When = PostTransaction",
            "Exec = /usr/bin/big-driver-manager-cli gpu configure --guest-tools",
        ):
            self.assertIn(line, hook)
        # An upgrade must not enable what an administrator disabled.
        self.assertNotIn("Operation = Upgrade", hook)
        # The X driver is the one guest package without a service.
        packages = {p for names, _units in VM_GUESTS.values() for p in names}
        for package in packages - {"xf86-input-vmmouse"}:
            self.assertIn(f"Target = {package}\n", hook)


class TestPolkit(unittest.TestCase):
    def test_every_request_needs_an_administrator(self):
        policy = (
            ROOT / "usr/share/polkit-1/actions/br.com.biglinux.drivermanager.cli.policy"
        )
        actions = ElementTree.parse(policy).getroot().findall("action")
        self.assertEqual(
            [a.get("id") for a in actions], ["br.com.biglinux.drivermanager.cli"]
        )
        defaults = {d.tag: d.text for d in actions[0].find("defaults")}
        self.assertEqual(
            defaults,
            {
                "allow_any": "auth_admin",
                "allow_inactive": "auth_admin",
                "allow_active": "auth_admin_keep",
            },
        )
        exec_path = actions[0].find(
            "annotate[@key='org.freedesktop.policykit.exec.path']"
        )
        self.assertEqual(exec_path.text, "/usr/bin/big-driver-manager-cli")


class TestHooks(unittest.TestCase):
    def test_kernel_hook_checks_every_kernel_install(self):
        hook = (HOOKS / "big-driver-manager-kernel.hook").read_text()
        self.assertIn("Target = usr/lib/modules/*/pkgbase", hook)
        self.assertIn("Exec = /usr/bin/big-driver-manager-cli gpu check", hook)

    def test_mhwd_compat_follows_mhwd_upgrades(self):
        hook = (HOOKS / "big-driver-manager-mhwd-compat.hook").read_text()
        for target in ("mhwd", "mhwd-db", "big-driver-manager-cli"):
            self.assertIn(f"Target = {target}\n", hook)


class TestMhwdCompat(unittest.TestCase):
    """What the hook writes into mhwd's scripts, as mhwd 0.6.6 ships them."""

    MHWD = 'KERNELS=$(pacman -Qqs "^linux[0-9][0-9]?([0-9])$")\n'
    MHWD_KERNEL = (
        "#!/bin/bash\n"
        'IFS=. read -r major minor _ <<< "$(uname -r)"\n'
        'current="linux$major$minor"\n'
        'echo "$current" "^linux[0-9][0-9]?([0-9])$"\n'
    )
    KERNELS = (
        "^linux[0-9][0-9]?([0-9])$|^linux-xanmod$|^linux-xanmod-lts$|^linux-big[0-9]*$"
    )

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def _install_mhwd(self):
        mhwd = self.root / "var/lib/mhwd/scripts/mhwd"
        mhwd_kernel = self.root / "usr/bin/mhwd-kernel"
        for path, text in ((mhwd, self.MHWD), (mhwd_kernel, self.MHWD_KERNEL)):
            path.parent.mkdir(parents=True)
            path.write_text(text)
        return mhwd, mhwd_kernel

    def _run_hook(self):
        script = COMPAT.read_text()
        for path in ("/var/lib/mhwd", "/usr/bin/mhwd-kernel"):
            script = script.replace(path, f"{self.root}{path}")
        subprocess.run(["bash"], input=script, text=True, check=True, cwd=self.root)

    def test_mhwd_learns_installed_and_running_kernels(self):
        mhwd, mhwd_kernel = self._install_mhwd()
        (self.root / "bin").mkdir()
        (self.root / "bin/uname").write_text("#!/bin/sh\necho 7.3.1-1-big\n")
        (self.root / "bin/uname").chmod(0o755)
        modules = self.root / "modules/7.3.1-1-big"
        modules.mkdir(parents=True)

        for _run in ("first", "again"):
            self._run_hook()
        self.assertEqual(mhwd.read_text(), f'KERNELS=$(pacman -Qqs "{self.KERNELS}")\n')
        patched = mhwd_kernel.read_text().replace(
            "/usr/lib/modules", str(self.root / "modules")
        )
        for package, current in (("linux-big73", "linux-big73"), (None, "linux73")):
            (modules / "pkgbase").unlink(missing_ok=True)
            if package:
                (modules / "pkgbase").write_text(f"{package}\n")
            answer = subprocess.run(
                ["bash"],
                input=patched,
                env={"PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"},
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            self.assertEqual(answer, f"{current} {self.KERNELS}\n")

    def test_older_hook_line_is_replaced(self):
        _mhwd, mhwd_kernel = self._install_mhwd()
        self._run_hook()
        expected = mhwd_kernel.read_text()
        older = (
            'case "$(uname -r)" in *-big) current="linux-big" ;; '
            '*) current="linux$major$minor" ;; esac'
        )
        mhwd_kernel.write_text(
            self.MHWD_KERNEL.replace('current="linux$major$minor"', older)
        )
        self._run_hook()
        self.assertEqual(mhwd_kernel.read_text(), expected)

    def test_nothing_happens_without_mhwd(self):
        self._run_hook()
        self.assertEqual(list(self.root.iterdir()), [])


class TestOldGpuManagerCommand(unittest.TestCase):
    def test_unread_status_leaves_mode_alone(self):
        script = Path(__file__).parents[1] / "usr/bin/biglinux-gpu-manager"
        for status, code, applied in (
            ('echo \'{"mode": "nvidia"}\'', 0, "gpu mode nvidia\n"),
            ("echo '{\"mode\": null}'", 0, "gpu mode hybrid\n"),
            ("exit 1", 1, ""),
        ):
            with self.subTest(status=status), TemporaryDirectory() as tmp:
                cli, log = Path(tmp) / "cli", Path(tmp) / "log"
                log.touch()
                cli.write_text(
                    f'[ "$2" = status ] && {{ {status}; exit; }}\necho "$*" >{log}\n'
                )
                text = script.read_text(encoding="utf-8").replace(
                    "/usr/bin/big-driver-manager-cli", f"/bin/sh {cli}"
                )
                copy = Path(tmp) / "manager"
                copy.write_text(text)
                result = subprocess.run(["bash", str(copy)], check=False)
                self.assertEqual(result.returncode, code)
                self.assertEqual(log.read_text(), applied)
