"""The safe video memory across boots, in a sandbox holding its three paths."""

import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT = (
    Path(__file__).resolve().parent.parent
    / "usr/lib/big-driver-manager/safe-video-versions"
)
SAFE_VIDEO = "# Written by big-driver-manager-cli: test\nLIBGL_ALWAYS_SOFTWARE=1\n"
SDDM = "[General]\nGreeterEnvironment=LIBGL_ALWAYS_SOFTWARE=1\n"


def _install(local: Path, name: str, version: str) -> None:
    """A package in a pacman local database (format 9), owning Mesa's EGL
    vendor file under a name other than mesa."""
    (local / "ALPM_DB_VERSION").write_text("9\n")
    for old in local.glob(f"{name}-*"):
        shutil.rmtree(old)
    package = local / f"{name}-{version}"
    package.mkdir()
    (package / "desc").write_text(f"%NAME%\n{name}\n\n%VERSION%\n{version}\n\n")
    (package / "files").write_text(
        "%FILES%\nusr/\nusr/share/\nusr/share/glvnd/\n"
        "usr/share/glvnd/egl_vendor.d/\n"
        "usr/share/glvnd/egl_vendor.d/50_mesa.json\n\n"
    )


def _can_sandbox() -> bool:
    # A build container may hold bwrap and still refuse it a namespace.
    return bool(shutil.which("bwrap")) and not subprocess.call(
        ["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"],
        stderr=subprocess.DEVNULL,
    )


@unittest.skipUnless(
    Path("/usr/share/glvnd/egl_vendor.d").is_dir() and _can_sandbox(),
    "needs bwrap and libglvnd",
)
class TestSafeVideoVersions(unittest.TestCase):
    def setUp(self):
        self.dir = TemporaryDirectory()
        root = Path(self.dir.name)
        self.state, self.run_dir, self.packages = (
            root / name for name in ("state", "run", "packages")
        )
        for directory in (self.state, self.run_dir, self.packages):
            directory.mkdir()
        _install(self.packages, "mesa-big", "26.3.0-1")
        self.safe_video = self.run_dir / "safe-video.env"
        self.sddm = self.run_dir / "sddm.conf"

    def tearDown(self):
        self.dir.cleanup()

    def _call(self, action):
        subprocess.run(
            [
                "bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                "--tmpfs", "/var/lib", "--dir", "/var/lib/pacman",
                "--bind", self.packages, "/var/lib/pacman/local",
                "--bind", self.state, "/var/lib/big-driver-manager",
                "--tmpfs", "/run", "--bind", self.run_dir, "/run/big-driver-manager",
                "--unshare-all", "--die-with-parent",
                # The real pacman, on the sandbox's database.
                "--setenv", "PATH", "/usr/bin",
                "bash", SCRIPT, action,
            ],
            check=True,
        )  # fmt: skip

    def _boot(self):
        """A new boot: /run is empty again, then the display manager starts."""
        self.safe_video.unlink(missing_ok=True)
        self.sddm.unlink(missing_ok=True)
        self._call("restore")
        return self.safe_video.read_text() if self.safe_video.exists() else None

    def _remember_after_a_black_screen(self):
        self.safe_video.write_text(SAFE_VIDEO)
        self.sddm.write_text(SDDM)
        self._call("remember")
        self._call("restore")  # the guard restarts the display manager on that boot

    def test_three_boots_in_software_then_the_driver(self):
        self._remember_after_a_black_screen()
        self.assertIn(
            "mesa-big 26.3.0-1", (self.state / "safe-video-versions").read_text()
        )
        for boot in range(3):
            with self.subTest(boot=boot):
                self.assertEqual(self._boot(), SAFE_VIDEO)
                self.assertEqual(self.sddm.read_text(), SDDM)
                # The login screen and the session read it as their own users.
                self.assertEqual(self.safe_video.stat().st_mode & 0o777, 0o644)
        self.assertIsNone(self._boot())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_new_driver_version_forgets(self):
        self._remember_after_a_black_screen()
        _install(self.packages, "mesa-big", "26.3.1-1")
        self.assertIsNone(self._boot())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_sddm_settings_only_from_an_sddm_boot(self):
        self._remember_after_a_black_screen()
        self.safe_video.unlink()
        self.sddm.unlink()
        self.safe_video.write_text(SAFE_VIDEO)
        self._call("remember")  # another display manager, no SDDM file
        self.assertFalse((self.state / "sddm.conf").exists())
        self.assertEqual(self._boot(), SAFE_VIDEO)
        self.assertFalse(self.sddm.exists())

    def test_damaged_memory_is_dropped(self):
        self._remember_after_a_black_screen()
        versions = self.state / "safe-video-versions"
        versions.write_text(versions.read_text().split("boots=")[0])
        self.assertIsNone(self._boot())
        self.assertEqual(list(self.state.iterdir()), [])

    def test_memory_without_software_settings_is_dropped(self):
        self._remember_after_a_black_screen()
        settings = self.state / "safe-video.env"
        settings.write_text("GSK_RENDERER=gl\n")
        self.assertIsNone(self._boot())
        self.assertEqual(list(self.state.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
