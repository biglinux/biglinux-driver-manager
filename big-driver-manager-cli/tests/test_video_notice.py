"""The login notice: what it shows for each video problem."""

import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "usr/share/big-driver-manager-cli/video-notice"


def notice(problem: list[str], live: bool = False, dialog: bool = False) -> str:
    """What the login notice ran for this ``gpu problem`` output: the
    notification's or the dialog's arguments, one per line, or ""."""
    with TemporaryDirectory() as t:
        bin_dir, shown = Path(t) / "bin", Path(t) / "shown"
        bin_dir.mkdir()
        record = f'#!/bin/sh\nprintf "%s\\n" "$@" >> {shown}\n'
        (bin_dir / "notify-send").write_text(record)
        (bin_dir / "notify-send").chmod(0o755)
        cli = bin_dir / "big-driver-manager-cli"
        cli.write_text("#!/bin/sh\n" + "".join(f"echo '{line}'\n" for line in problem))
        cli.chmod(0o755)
        if live:
            (Path(t) / "livefs-pkgs.txt").touch()
            (Path(t) / "nvidia-fallback").write_text("reason\n")
        dialog_path = Path(t) / "video-problem-dialog.py"
        if dialog:
            dialog_path.write_text(
                f"import pathlib, sys; pathlib.Path({str(shown)!r}).write_text(sys.argv[1])"
            )
        env = os.environ | {
            "PATH": f"{bin_dir}:/usr/bin",
            "BIG_DRIVER_MANAGER_LIVE": str(Path(t) / "livefs-pkgs.txt"),
            "BIG_DRIVER_MANAGER_NVIDIA_FALLBACK": str(Path(t) / "nvidia-fallback"),
            "BIG_DRIVER_MANAGER_VIDEO_DIALOG": str(dialog_path),
            "LANGUAGE": "en",
        }
        result = subprocess.run([str(SCRIPT)], env=env, check=False, timeout=10)
        assert result.returncode == 0
        return shown.read_text() if shown.exists() else ""


MISMATCH = [
    "nvidia-version-mismatch",
    "NVIDIA driver did not start",
    "Versions differ.",
]


class TestVideoNotice(unittest.TestCase):
    def test_problem_is_notified_with_its_words(self):
        shown = notice(MISMATCH)
        self.assertIn("--app-name=Driver Manager", shown)
        self.assertIn("NVIDIA driver did not start\nVersions differ.", shown)

    def test_dialog_explains_when_installed(self):
        self.assertEqual(notice(MISMATCH, dialog=True), "nvidia-version-mismatch")

    def test_working_video_says_nothing(self):
        self.assertEqual(notice([]), "")

    def test_live_nvidia_fallback_is_announced(self):
        self.assertIn("NVIDIA driver not in use", notice([], live=True))
