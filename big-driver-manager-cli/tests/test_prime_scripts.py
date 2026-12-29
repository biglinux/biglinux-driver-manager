"""The scripts that put a hybrid machine's picture on the screen under Xorg."""

import os
import stat
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core import gpu_mode

SHARE = Path(__file__).resolve().parent.parent / "usr/share/big-driver-manager-cli"


class TestPrimeScripts(unittest.TestCase):
    PROVIDERS = (
        "Providers: number : 2\n"
        "Provider 0: id: 0x1b8 cap: 0x1, Source Output crtcs: 4 outputs: 1 "
        "associated providers: 0 name:NVIDIA-0\n"
        "Provider 1: id: 0x45 cap: 0xf, Source Output, Sink Output crtcs: 3 outputs: 2 "
        "associated providers: 0 name:Unknown AMD Radeon GPU @ pci:0000:05:00.0\n"
    )

    def _fake_bin(self, tmp: Path) -> Path:
        bin_dir = tmp / "bin"
        bin_dir.mkdir()
        xrandr = bin_dir / "xrandr"
        xrandr.write_text(
            "#!/bin/sh\n"
            f'echo "$*" >> "{tmp}/xrandr.log"\n'
            f'[ "$1" = --listproviders ] && cat "{tmp}/providers"\n'
            "exit 0\n"
        )
        xrandr.chmod(xrandr.stat().st_mode | stat.S_IEXEC)
        (tmp / "providers").write_text(self.PROVIDERS)
        return bin_dir

    def test_providers_chosen_by_id(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            env = dict(
                os.environ,
                PATH=f"{self._fake_bin(tmp)}:{os.environ['PATH']}",
                XDG_SESSION_TYPE="x11",
            )
            subprocess.run(["sh", str(SHARE / "prime-xrandr.sh")], env=env, check=True)
            log = (tmp / "xrandr.log").read_text().splitlines()
        self.assertIn("--setprovideroutputsource 0x45 0x1b8", log)
        self.assertIn("--auto", log)

    def test_does_nothing_on_wayland(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            env = dict(
                os.environ,
                PATH=f"{self._fake_bin(tmp)}:{os.environ['PATH']}",
                XDG_SESSION_TYPE="wayland",
            )
            subprocess.run(["sh", str(SHARE / "prime-xrandr.sh")], env=env, check=True)
            self.assertFalse((tmp / "xrandr.log").exists())

    def test_lightdm_wrapper_chains_previous_script(self):
        with TemporaryDirectory() as t:
            tmp = Path(t)
            conf_d = tmp / "lightdm/lightdm.conf.d"
            conf_d.mkdir(parents=True)
            previous = tmp / "sync-wallpaper"
            previous.write_text(f'#!/bin/sh\necho ran > "{tmp}/previous.log"\n')
            previous.chmod(0o755)
            (conf_d / "99-comm-sync-wallpaper.conf").write_text(
                f"[Seat:*]\ndisplay-setup-script={previous}\n"
            )
            # The checkout's wrapper, not the host's installed copy: without
            # its self-exclusion it would run itself instead of the previous.
            wrapper = SHARE / "prime-xrandr-lightdm.sh"
            (conf_d / "zz-big-driver-manager-prime.conf").write_text(
                gpu_mode.LIGHTDM_DROPIN_TEXT.replace(
                    gpu_mode.PRIME_SCRIPT_LIGHTDM, str(wrapper)
                )
            )
            env = dict(
                os.environ,
                BDM_LIGHTDM_DIR=str(tmp / "lightdm"),
                BDM_PRIME_SCRIPT="true",
            )
            subprocess.run(["sh", str(wrapper)], env=env, check=True, timeout=20)
            self.assertEqual((tmp / "previous.log").read_text().strip(), "ran")

    def _lightdm_wrapper_runs(self, tmp: Path, setup_scripts: dict, executable=True):
        """Run the checkout's wrapper with ``setup_scripts`` (conf file name:
        script name) in lightdm.conf.d; the scripts it ran, in order."""
        conf_d = tmp / "lightdm/lightdm.conf.d"
        conf_d.mkdir(parents=True)
        log = tmp / "ran.log"
        for name in ("prime", *setup_scripts.values()):
            script = tmp / name
            script.write_text(f'#!/bin/sh\necho {name} >> "{log}"\n')
            script.chmod(0o755 if executable or name == "prime" else 0o644)
        for conf, name in setup_scripts.items():
            (conf_d / conf).write_text(f"[Seat:*]\ndisplay-setup-script={tmp / name}\n")
        wrapper = SHARE / "prime-xrandr-lightdm.sh"
        (conf_d / "zz-big-driver-manager-prime.conf").write_text(
            gpu_mode.LIGHTDM_DROPIN_TEXT.replace(
                gpu_mode.PRIME_SCRIPT_LIGHTDM, str(wrapper)
            )
        )
        env = dict(
            os.environ,
            BDM_LIGHTDM_DIR=str(tmp / "lightdm"),
            BDM_PRIME_SCRIPT=str(tmp / "prime"),
        )
        subprocess.run(["sh", str(wrapper)], env=env, check=True, timeout=20)
        return log.read_text().split() if log.exists() else []

    def test_lightdm_wrapper_sets_prime_up_first(self):
        with TemporaryDirectory() as t:
            ran = self._lightdm_wrapper_runs(Path(t), {"50-sync.conf": "sync"})
        self.assertEqual(ran, ["prime", "sync"])

    def test_lightdm_wrapper_chains_the_last_setting(self):
        # LightDM reads lightdm.conf.d in order: the last setting is in force.
        setup_scripts = {"50-early.conf": "early", "60-late.conf": "late"}
        with TemporaryDirectory() as t:
            ran = self._lightdm_wrapper_runs(Path(t), setup_scripts)
        self.assertEqual(ran, ["prime", "late"])

    def test_lightdm_wrapper_skips_unrunnable_previous(self):
        # check=True: as display-setup-script the wrapper must exit 0.
        with TemporaryDirectory() as t:
            ran = self._lightdm_wrapper_runs(
                Path(t), {"50-sync.conf": "sync"}, executable=False
            )
        self.assertEqual(ran, ["prime"])


class TestSddmChaining(unittest.TestCase):
    def test_runs_the_last_display_command_configured(self):
        """Where SDDM reads its settings, in its order."""
        shipped = "usr/lib/sddm/sddm.conf.d/10-theme.conf"
        local = "etc/sddm.conf.d/20-screens"
        for configured in ((shipped,), (shipped, local), (local, "etc/sddm.conf")):
            with TemporaryDirectory() as t, self.subTest(configured):
                root = Path(t)
                for relative in configured:
                    script = root / Path(relative).name.replace(".conf", "-setup")
                    script.write_text(f'#!/bin/sh\necho {relative} > "{root}/ran"\n')
                    script.chmod(0o755)
                    setting = root / relative
                    setting.parent.mkdir(parents=True, exist_ok=True)
                    setting.write_text(f"[X11]\nDisplayCommand={script}\n")
                own = root / gpu_mode.SDDM_DROPIN
                own.parent.mkdir(parents=True, exist_ok=True)
                own.write_text(gpu_mode.SDDM_DROPIN_TEXT)
                env = dict(os.environ, BDM_SDDM_ROOT=str(root), BDM_PRIME_SCRIPT="true")
                subprocess.run(
                    ["sh", str(SHARE / "prime-xrandr-sddm.sh")], env=env, check=True
                )
                self.assertEqual((root / "ran").read_text().strip(), configured[-1])
