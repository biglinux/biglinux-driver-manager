"""Units, hooks and the mhwd compatibility kept while mhwd is still around."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
UNITS = ROOT / "usr/lib/systemd/system"
HOOKS = ROOT / "usr/share/libalpm/hooks"
SAFE_GRAPHICS = ROOT / "etc/grub.d/11_big-driver-manager-safe-graphics"
COMPAT = ROOT / "usr/share/libalpm/scripts/big-driver-manager-mhwd-compat"


class TestUnits(unittest.TestCase):
    def test_live_service_leaves_mhwd_media_to_mhwd_live(self):
        unit = (UNITS / "big-driver-manager-live.service").read_text()
        self.assertIn("ConditionPathExists=/livefs-pkgs.txt", unit)
        self.assertIn("ConditionPathExists=!/usr/bin/mhwd", unit)
        self.assertIn("--from-cmdline --pmconfig /opt/mhwd/pacman-mhwd.conf", unit)
        self.assertIn(
            "BindReadOnlyPaths=-/usr/lib/biglinux-livecd/shims/mkinitcpio", unit
        )

    def test_gpu_service_runs_before_the_display_manager(self):
        unit = (UNITS / "big-driver-manager-gpu.service").read_text()
        self.assertIn("Before=display-manager.service", unit)
        self.assertIn("ExecStart=/usr/bin/big-driver-manager-cli gpu boot", unit)
        # Only machines with an NVIDIA card make the display manager wait for it.
        self.assertIn("grep -qsx 0x10de /sys/bus/pci/devices/*/vendor", unit)


class TestDisplayGuardUnits(unittest.TestCase):
    def test_guard_does_not_hold_graphical_target_back(self):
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

    def test_remembered_safe_video_before_each_login_screen(self):
        from core import gpu_cli

        for unit in gpu_cli.SAFE_VIDEO_DISPLAY_MANAGERS:
            with self.subTest(unit):
                drop_in = (UNITS / f"{unit}.d/big-driver-manager.conf").read_text()
                self.assertIn(
                    "ExecStartPre=-/usr/lib/big-driver-manager/safe-video-versions restore",
                    drop_in,
                )

    def test_user_sessions_read_the_safe_video_settings(self):
        from core import gpu_fallback

        generator = (
            ROOT
            / "usr/lib/systemd/user-environment-generators/90-big-driver-manager-safe-video"
        ).read_text()
        self.assertIn(str(gpu_fallback.SAFE_VIDEO), generator)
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
        script = (ROOT / "usr/share/big-driver-manager-cli/video-notice").read_text()
        self.assertIn(str(gpu_fallback.SAFE_VIDEO), script)

    def test_sddm_reads_the_safe_video_settings(self):
        from core import gpu_fallback

        link = ROOT / "etc/sddm.conf.d" / gpu_fallback.SDDM_SAFE_VIDEO_LINK
        self.assertEqual(link.readlink(), gpu_fallback.SAFE_VIDEO_SDDM)
        # Xorg takes SDDM's own environment, and GNOME Shell its unit's.
        for drop_in in (
            UNITS / "sddm.service.d/big-driver-manager.conf",
            ROOT
            / "usr/lib/systemd/user/org.gnome.Shell@.service.d/big-driver-manager.conf",
        ):
            self.assertIn(
                f"EnvironmentFile=-{gpu_fallback.SAFE_VIDEO}", drop_in.read_text()
            )

    def test_seat_login_shells_read_the_safe_video_settings(self):
        from core import gpu_fallback

        script = (ROOT / "etc/profile.d/big-driver-manager-safe-video.sh").read_text()
        with TemporaryDirectory() as t:
            settings = Path(t) / "safe-video.env"
            settings.write_text("# Written by test\n" + gpu_fallback.SAFE_VIDEO_TEXT)
            profile = Path(t) / "profile.sh"
            profile.write_text(
                script.replace(str(gpu_fallback.SAFE_VIDEO), str(settings))
            )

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
        for setting in gpu_fallback.SAFE_VIDEO_TEXT.splitlines():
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


class TestNvidiaHook(unittest.TestCase):
    def test_driver_changes_set_up_the_files(self):
        hook = (HOOKS / "big-driver-manager-nvidia.hook").read_text()
        for line in (
            "Type = Package",
            "Operation = Install",
            "Operation = Remove",
            "Target = nvidia-utils",
            "When = PostTransaction",
            "Exec = /usr/bin/big-driver-manager-cli gpu configure --no-load",
        ):
            self.assertIn(line, hook)
        # An upgrade keeps the files and a persisted nouveau fallback.
        self.assertNotIn("Operation = Upgrade", hook)


class TestPolkit(unittest.TestCase):
    def test_every_request_needs_an_administrator(self):
        from xml.etree import ElementTree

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

    def test_mhwd_compat_teaches_linux_big_and_xanmod(self):
        text = COMPAT.read_text()
        self.assertIn("^linux-big$", text)
        self.assertIn("^linux-xanmod$|^linux-xanmod-lts$", text)
        subprocess.run(["bash", "-n", str(COMPAT)], check=True)

    def test_mhwd_compat_does_nothing_without_mhwd(self):
        self.assertIn(
            "[[ -f /var/lib/mhwd/scripts/mhwd ]] || exit 0", COMPAT.read_text()
        )


# What 10_linux prints, trimmed: the newest kernel at the top, then the submenu.
LINUX_ENTRIES = r"""#!/bin/sh
cat <<END
menuentry 'BigLinux' --class os \$menuentry_id_option 'gnulinux-simple-abc' {
	savedefault
	linux /boot/vmlinuz-6.18 root=UUID=abc rw $GRUB_CMDLINE_LINUX_DEFAULT
}
submenu 'Advanced options for BigLinux' \$menuentry_id_option 'gnulinux-advanced-abc' {
	menuentry 'BigLinux (Kernel: 6.18)' --class os \$menuentry_id_option 'gnulinux-6.18-advanced-abc' {
	}
}
END
"""


class TestSafeGraphicsEntry(unittest.TestCase):
    def test_newest_kernel_without_gpu_drivers(self):
        with TemporaryDirectory() as t:
            grub_d = Path(t)
            (grub_d / "10_linux").write_text(LINUX_ENTRIES, encoding="utf-8")
            script = grub_d / SAFE_GRAPHICS.name
            script.write_bytes(SAFE_GRAPHICS.read_bytes())
            for executable in (grub_d / "10_linux", script):
                executable.chmod(0o755)
            entry = subprocess.run(
                [script],
                env={
                    "PATH": "/usr/bin",
                    "LANGUAGE": "C",
                    "GRUB_CMDLINE_LINUX_DEFAULT": "quiet i915.modeset=1 nvidia_drm.modeset=1",
                },
                capture_output=True,
                check=True,
                encoding="utf-8",
            ).stdout.splitlines()
        self.assertEqual(
            entry[0],
            "menuentry 'BigLinux (Safe graphics)' --class os "
            "$menuentry_id_option 'safe-graphics-gnulinux-simple-abc' {",
        )
        self.assertEqual(entry[-1], "}")
        # The newest kernel only, never the advanced submenu.
        self.assertEqual(sum("menuentry" in line for line in entry), 1)
        self.assertNotIn("\tsavedefault", entry)
        cmdline = entry[1].split()
        # The last value of a module parameter wins.
        for driver in ("i915", "nvidia_drm"):
            self.assertGreater(
                cmdline.index(f"{driver}.modeset=0"),
                cmdline.index(f"{driver}.modeset=1"),
            )
        self.assertIn("nomodeset", cmdline)
        self.assertIn(
            "module_blacklist=nvidia,nvidia_drm,nvidia_modeset,nvidia_uvm", cmdline
        )

    def test_update_grub_follows_the_entry(self):
        hook = (HOOKS / "big-driver-manager-safe-graphics.hook").read_text()
        self.assertIn(f"Target = {SAFE_GRAPHICS.relative_to(ROOT)}", hook)
        # Only where GRUB is set up: elsewhere every install reported a failure.
        # zz-update-grub.hook, where installed, writes the menu once at the end.
        self.assertIn(
            "if [ -x /usr/bin/update-grub ] && [ -e /boot/grub/grub.cfg ] "
            "&& [ ! -e /usr/share/libalpm/hooks/zz-update-grub.hook ]; "
            "then exec /usr/bin/update-grub; fi",
            hook,
        )

    def test_removal_grub_update_guarded(self):
        script = (ROOT.parent / "pkgbuild/big-driver-manager-cli.install").read_text()
        post_remove = script.split("post_remove() {", 1)[1].split("\n}", 1)[0]
        self.assertIn(
            "if [ -x /usr/bin/update-grub ] && [ -e /boot/grub/grub.cfg ]; then",
            post_remove,
        )


if __name__ == "__main__":
    unittest.main()
