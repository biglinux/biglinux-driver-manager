"""core.nvidia_modeset: finding and undoing modeset=0."""

import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import initramfs, nvidia_modeset, running_system, term


class TestModeset(unittest.TestCase):
    def test_modeset_off_lines_commented_with_copy(self):
        with TemporaryDirectory() as t:
            etc, usr = Path(t) / "etc", Path(t) / "usr"
            etc.mkdir()
            usr.mkdir()
            conf = etc / "zz-old.conf"
            original = (
                "# configuração\r\n"
                "options nvidia-drm modeset=0 fbdev=1\r\n"
                "options nvidia_drm modeset=off\r\n"
            )
            conf.write_text(original, encoding="latin-1", newline="")
            conf.chmod(0o600)
            continued = etc / "continued.conf"
            # kmod joins the lines with nothing between: fbdev=1.
            continued.write_text("options nvidia_drm modeset=0 fbdev=\\\n1\n")
            (etc / "zz-old.conf.bak").write_text("the administrator's own copy\n")
            (etc / "nvidia.conf").write_text("options nvidia_drm modeset=1\n")
            # Shadowed by the administrator's file of the same name.
            (usr / "nvidia.conf").write_text("options nvidia_drm modeset=0\n")
            (usr / "pkg.conf").write_text("options nvidia_drm modeset=N\n")
            cmdline = ["quiet", "nvidia_drm.modeset=0"]
            found = nvidia_modeset.off_sources(cmdline, (etc, usr))
            self.assertEqual(
                [(s.path, s.line, s.lines) for s in found],
                [
                    (None, 0, 1),
                    (continued, 1, 2),
                    (conf, 2, 1),
                    (conf, 3, 1),
                    (usr / "pkg.conf", 1, 1),
                ],
            )
            with patch.object(nvidia_modeset, "MODPROBE_DIRS", (etc,)):
                self.assertEqual(
                    [nvidia_modeset.editable(s) for s in found],
                    [False, True, True, True, False],
                )
                _, copy = nvidia_modeset.turn_on(found[1:4])
            self.assertEqual(
                conf.read_bytes().decode("latin-1"),
                "# configuração\r\n"
                "# options nvidia-drm modeset=0 fbdev=1\r\n"
                "options nvidia-drm fbdev=1\r\n"
                "# options nvidia_drm modeset=off\r\n",
            )
            self.assertEqual(
                continued.read_text(),
                "# options nvidia_drm modeset=0 fbdev=\\\n# 1\n"
                "options nvidia_drm fbdev=1\n",
            )
            self.assertEqual(copy.name, "zz-old.conf.bak1")
            self.assertEqual(copy.read_bytes().decode("latin-1"), original)
            self.assertEqual(stat.S_IMODE(conf.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(copy.stat().st_mode), 0o600)
            self.assertIn("own copy", (etc / "zz-old.conf.bak").read_text())

    def test_modeset_edit_refuses_other_sources(self):
        with TemporaryDirectory() as t:
            etc = Path(t)
            conf = etc / "nvidia.conf"
            conf.write_text("options nvidia_drm modeset=0\n")
            text = "options nvidia_drm modeset=0"
            link = etc / "link.conf"
            link.symlink_to(conf)
            # link, kernel argument, package file, a line gone since it was read
            for refused in (
                nvidia_modeset.ModesetSource(link, 1, text),
                nvidia_modeset.ModesetSource(None, 0, "nvidia_drm.modeset=0"),
                nvidia_modeset.ModesetSource(
                    Path("/usr/lib/modprobe.d/x.conf"), 1, text
                ),
                nvidia_modeset.ModesetSource(conf, 9, text),
            ):
                with (
                    patch.object(nvidia_modeset, "MODPROBE_DIRS", (etc,)),
                    self.subTest(refused=refused),
                    self.assertRaises(ValueError),
                ):
                    nvidia_modeset.turn_on([refused])
            self.assertEqual(conf.read_text(), text + "\n")

    def test_enable_modeset_needs_editable_setting(self):
        package = nvidia_modeset.ModesetSource(
            Path("/usr/lib/modprobe.d/x.conf"), 1, "x"
        )
        own = nvidia_modeset.ModesetSource(Path("/etc/modprobe.d/x.conf"), 1, "x")
        # sources, rebuild owed by an earlier run -> exit code, rebuild(needed)
        for sources, owed, code, rebuilt in (
            ([], False, term.EXIT_FAILED, None),
            ([package], False, term.EXIT_FAILED, None),
            ([own], False, term.EXIT_OK, True),
            ([], True, term.EXIT_OK, False),
        ):
            with (
                TemporaryDirectory() as t,
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed") as owed_file,
                patch.object(running_system, "cmdline_args", return_value=[]),
                patch.object(nvidia_modeset, "off_sources", return_value=sources),
                patch.object(nvidia_modeset, "turn_on", return_value=[Path("/b")]),
                patch.object(initramfs, "rebuild", return_value=True) as rebuild,
            ):
                if owed:
                    owed_file.touch()
                with self.subTest(sources=[str(s.path) for s in sources], owed=owed):
                    self.assertEqual(nvidia_modeset.enable(), code)
                    called = rebuild.call_args.args[0] if rebuild.called else None
                    self.assertEqual(called, rebuilt)

    def test_enable_modeset_owes_rebuild_before_editing(self):
        own = nvidia_modeset.ModesetSource(Path("/etc/modprobe.d/x.conf"), 1, "x")
        with (
            TemporaryDirectory() as t,
            patch.object(initramfs, "REBUILD_OWED", Path(t) / "owed"),
            patch.object(running_system, "cmdline_args", return_value=[]),
            patch.object(nvidia_modeset, "off_sources", return_value=[own]),
            patch.object(nvidia_modeset, "turn_on", side_effect=OSError("gone")),
        ):
            self.assertEqual(nvidia_modeset.enable(), term.EXIT_FAILED)
            self.assertTrue((Path(t) / "owed").exists())

    def test_modeset_edit_needs_its_mark(self):
        """Without the mark a run stopped halfway leaves no trace: no edit."""
        own = nvidia_modeset.ModesetSource(Path("/etc/modprobe.d/x.conf"), 1, "x")
        with TemporaryDirectory() as t:
            (Path(t) / "state").symlink_to(Path(t) / "missing")
            with (
                patch.object(initramfs, "REBUILD_OWED", Path(t) / "state/owed"),
                patch.object(running_system, "cmdline_args", return_value=[]),
                patch.object(nvidia_modeset, "off_sources", return_value=[own]),
                patch.object(nvidia_modeset, "turn_on") as edit,
                patch.object(term, "show_error"),
            ):
                self.assertEqual(nvidia_modeset.enable(), term.EXIT_FAILED)
            edit.assert_not_called()
