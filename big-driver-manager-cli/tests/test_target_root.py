"""core.target_root: which --root and --pmconfig are refused."""

import argparse
import os
import stat
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import target_root

TARGET = "/run/media/user/stick/root"
CONFIG = str(target_root.OFFLINE_PACMAN_CONFIG)
ROOT_OWNED = (stat.S_IFDIR | 0o755, 0)
USER_OWNED = (stat.S_IFDIR | 0o755, 1000)
WRITABLE = (stat.S_IFDIR | 0o777, 0)
GROUP_WRITABLE = (stat.S_IFDIR | 0o775, 0)
STICKY = (stat.S_IFDIR | stat.S_ISVTX | 0o777, 0)
LINK = (stat.S_IFLNK | 0o777, 0)


def refusal(root: Path | None = None, pmconfig: Path | None = None) -> str | None:
    return target_root.refusal(argparse.Namespace(root=root, pmconfig=pmconfig))


class TestRefusal(unittest.TestCase):
    """Guards: security refusal: root runs what these paths hold."""

    def _refusal(self, option, path, changed=None, nosuid=False, real=None):
        """The answer where every path is a directory of root's, but for those
        *changed* gives another (mode, owner)."""

        def lstat(name):
            mode, owner = (changed or {}).get(str(name), ROOT_OWNED)
            return os.stat_result((mode, 0, 0, 0, owner, 0, 0, 0, 0, 0))

        mount = [4096, 4096, 1, 1, 1, 1, 1, 1, os.ST_NOSUID if nosuid else 0, 255]
        with ExitStack() as patches:
            patches.enter_context(patch.object(os, "lstat", side_effect=lstat))
            patches.enter_context(
                patch.object(os, "statvfs", return_value=os.statvfs_result(mount))
            )
            if real:
                patches.enter_context(
                    patch.object(os.path, "realpath", return_value=real)
                )
            return refusal(**{option: Path(path)})

    def test_paths_only_root_controls_are_accepted(self):
        self.assertIsNone(self._refusal("root", TARGET))
        self.assertIsNone(self._refusal("pmconfig", CONFIG))
        # /tmp, where the installer mounts its target.
        self.assertIsNone(self._refusal("root", TARGET, {"/run/media": STICKY}))

    def test_paths_someone_else_controls_are_refused(self):
        for option, path, changed, reason in (
            ("root", TARGET, {TARGET: USER_OWNED}, "stick/root is not owned by"),
            ("root", TARGET, {f"{TARGET}/etc": LINK}, "root/etc is a symbolic link"),
            ("root", TARGET, {f"{TARGET}/usr": GROUP_WRITABLE}, "root/usr is writable"),
            (
                "root",
                TARGET,
                {f"{TARGET}/etc/pacman.d/hooks": WRITABLE},
                "pacman.d/hooks is writable",
            ),
            ("root", TARGET, {f"{TARGET}/usr/share": WRITABLE}, "share is writable"),
            (
                "root",
                TARGET,
                {f"{TARGET}/usr/share/libalpm": LINK},
                "libalpm is a symbolic link",
            ),
            ("root", TARGET, {"/run/media/user": USER_OWNED}, "/user is not owned by"),
            ("root", TARGET, {"/run/media": WRITABLE}, "/run/media is writable"),
            ("pmconfig", CONFIG, {"/opt": USER_OWNED}, "/opt is not owned by"),
            ("pmconfig", CONFIG, {"/opt": GROUP_WRITABLE}, "/opt is writable"),
            ("pmconfig", CONFIG, {"/opt/mhwd": WRITABLE}, "/opt/mhwd is writable"),
            # Any user could plant the repository the configuration names.
            ("pmconfig", CONFIG, {"/opt/mhwd": STICKY}, "/opt/mhwd is writable"),
        ):
            with self.subTest(option=option, changed=changed):
                self.assertIn(reason, self._refusal(option, path, changed) or "")

    def test_mounts_that_ignore_setuid_are_refused(self):
        for option, path in (("root", TARGET), ("pmconfig", CONFIG)):
            with self.subTest(option=option):
                reason = self._refusal(option, path, nosuid=True)
                self.assertIn("nosuid mount", reason or "")

    def test_names_that_resolve_elsewhere_are_refused(self):
        reason = self._refusal("root", "/run/media/user/stick/../stick/root")
        self.assertIn("contains ..", reason or "")
        reason = self._refusal("pmconfig", CONFIG, real="/home/user/pacman.conf")
        self.assertIn("resolves to", reason or "")
        with TemporaryDirectory() as directory:
            link = Path(directory) / "link"
            link.symlink_to("/usr")
            self.assertIn("resolves to", refusal(root=link) or "")

    def test_only_the_offline_configuration_is_accepted(self):
        for path in (
            # Root's, mode 0444 in a 0555 directory, and the caller's argv.
            "/tmp/calamares-root/proc/4242/cmdline",
            "/etc/pacman.conf",
        ):
            with self.subTest(path=path):
                reason = self._refusal("pmconfig", path)
                self.assertIn(f"only {CONFIG}", reason or "")

    def test_missing_target_is_refused(self):
        self.assertIn("No such file", refusal(root=Path("/nonexistent")) or "")
