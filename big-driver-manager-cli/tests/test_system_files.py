"""core.system_files: files replaced whole, inside the target."""

import os
import threading
import unittest
import unittest.mock
from pathlib import Path
from tempfile import TemporaryDirectory

from core import gpu_mode, gpu_plan, system_files
from gpu_fakes import HYBRID


class TestWrite(unittest.TestCase):
    def test_failed_write_keeps_old_file(self):
        with TemporaryDirectory() as t:
            target = Path(t) / "etc/modprobe.d/x.conf"
            system_files.write_atomically(target, "blacklist nvidia\n")
            with (
                unittest.mock.patch.object(
                    system_files.os, "replace", side_effect=OSError(28, "full")
                ),
                self.assertRaises(OSError),
            ):
                system_files.write_atomically(target, "options nvidia x=1\n")
            self.assertEqual(target.read_text(), "blacklist nvidia\n")
            self.assertEqual(os.listdir(target.parent), ["x.conf"])
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o644)

    def test_files_readable_under_any_umask(self):
        with TemporaryDirectory() as t:
            target = Path(t) / "etc/xdg/autostart/x.desktop"
            previous = os.umask(0o077)
            try:
                system_files.write_atomically(target, "[Desktop Entry]\n")
                system_files.write_atomically(target, "[Desktop Entry]\nName=x\n")
            finally:
                os.umask(previous)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o644)
            for directory in (target.parent, target.parent.parent):
                self.assertEqual(os.stat(directory).st_mode & 0o777, 0o755)

    def test_private_file_gets_a_private_directory(self):
        with TemporaryDirectory() as t:
            target = Path(t) / "big-driver-manager/settings.json"
            system_files.write_atomically(target, "{}", 0o600)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
            self.assertEqual(os.stat(target.parent).st_mode & 0o777, 0o700)

    def test_write_files_is_idempotent(self):
        with TemporaryDirectory() as t:
            root = Path(t)
            files = {gpu_plan.NVIDIA_MODULES_LOAD: gpu_plan.NVIDIA_MODULES_LOAD_TEXT}
            self.assertEqual(len(system_files.write_files(files, root)), 1)
            self.assertEqual(system_files.write_files(files, root), [])
            self.assertEqual(
                (root / gpu_plan.NVIDIA_MODULES_LOAD).read_text(),
                gpu_plan.NVIDIA_MODULES_LOAD_TEXT,
            )

    def test_dead_writers_staging_is_removed(self):
        with TemporaryDirectory() as t:
            target = Path(t) / "x.conf"
            dead = Path(t) / ".x.conf.999999999"
            alive = Path(t) / f".x.conf.{os.getppid()}"
            other = Path(t) / ".y.conf.999999999"
            for path in (dead, alive, other):
                path.write_text("partial")
            system_files.write_atomically(target, "new\n")
            self.assertEqual(target.read_text(), "new\n")
            self.assertFalse(dead.exists())
            self.assertTrue(alive.exists())
            self.assertTrue(other.exists())

    def test_threads_replace_one_file_whole(self):
        """Guards: concurrency: two detections can save kernel.org's list."""
        with TemporaryDirectory() as t:
            target = Path(t) / "x.json"
            second = threading.Thread(
                target=system_files.write_atomically, args=(target, "second")
            )
            set_mode = os.fchmod

            def start_second(fd, mode):
                set_mode(fd, mode)
                if second.ident is None:
                    second.start()
                    second.join(0.1)

            with unittest.mock.patch.object(system_files.os, "fchmod", start_second):
                system_files.write_atomically(target, "first")
                second.join()
            self.assertEqual(target.read_text(), "second")
            self.assertEqual(os.listdir(t), ["x.json"])

    def test_staging_of_another_account_stays(self):
        """Guards: security: root clears only what root left behind."""
        with TemporaryDirectory() as t:
            left = Path(t) / ".x.conf.999999999"
            left.touch()
            other_account = os.geteuid() + 1
            with unittest.mock.patch.object(
                system_files.os, "geteuid", return_value=other_account
            ):
                system_files.write_atomically(Path(t) / "x.conf", "new\n")
            self.assertTrue(left.exists())

    def test_link_to_same_text_is_replaced(self):
        """Guards: regression: its target in the running system can hold the
        same text while inside the root it is another file."""
        cases = (
            (gpu_mode.NVIDIA_PRIMARY_XORG, gpu_mode.NVIDIA_PRIMARY_XORG_TEXT),
            (gpu_plan.NVIDIA_MODULES_LOAD, gpu_plan.NVIDIA_MODULES_LOAD_TEXT),
        )
        for relative, text in cases:
            with TemporaryDirectory() as t, TemporaryDirectory() as host:
                root = Path(t)
                outside = Path(host) / "same.conf"
                outside.write_text(text)
                (root / relative).parent.mkdir(parents=True)
                (root / relative).symlink_to(outside)
                if relative == gpu_mode.NVIDIA_PRIMARY_XORG:
                    gpu_mode.apply_mode("nvidia", HYBRID, root)
                else:
                    system_files.write_files({relative: text}, root)
                with self.subTest(relative):
                    self.assertFalse((root / relative).is_symlink())
                    self.assertEqual((root / relative).read_text(), text)
                    self.assertEqual(outside.read_text(), text)
