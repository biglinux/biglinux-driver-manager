"""core.safe_video: the software drawing settings."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core import gpu_fallback, safe_video


class TestSettings(unittest.TestCase):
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

    def test_forgetting_software_keeps_the_nouveau_fallback(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            for relative in (
                *safe_video.REMEMBERED,
                gpu_fallback.PERSIST_REASON,
            ):
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                (root / relative).write_text("x\n")
            removed = safe_video.forget(root)
            self.assertEqual(removed, list(safe_video.REMEMBERED))
            self.assertTrue((root / gpu_fallback.PERSIST_REASON).exists())
