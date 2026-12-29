"""core.pacman: what each query makes of pacman's answers, recorded from
pacman 7 in the C locale."""

import os
import subprocess
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import pacman
from core.pacman import PackageFile, RepositoryPackage
from core.subprocess_env import CommandError


def answered(returncode=0, stdout="", stderr=""):
    """subprocess.run with one answer for every command."""
    return patch.object(
        pacman.subprocess,
        "run",
        side_effect=lambda command, **_options: subprocess.CompletedProcess(
            command, returncode, stdout, stderr
        ),
    )


def failing(error):
    return patch.object(pacman.subprocess, "run", side_effect=error)


class TestQueries(unittest.TestCase):
    def test_no_answer_is_an_error(self):
        """Guards: recovery: an unread database never passes for a system
        without packages or a repository without them."""
        locked = "error: could not open database\n"
        no_answers = (
            answered(1, "", locked),
            failing(FileNotFoundError("pacman")),
            failing(subprocess.TimeoutExpired(["pacman"], 60)),
        )
        queries = (
            pacman.installed_versions,
            pacman.repositories,
            lambda: pacman.package_files("mesa"),
            lambda: pacman.removal_breaks(["mesa"]),
            lambda: pacman.repository_files(["mesa"]),
        )
        for query in queries:
            for no_answer in no_answers:
                with (
                    self.subTest(query=query, no_answer=no_answer),
                    no_answer,
                    self.assertRaises(CommandError),
                ):
                    query()

    def test_error_names_what_pacman_said(self):
        with (
            answered(1, "", "error: failed to initialize alpm library\n"),
            self.assertRaisesRegex(CommandError, "failed to initialize alpm library"),
        ):
            pacman.installed_versions()

    def test_installed_versions(self):
        with answered(0, "linux-big73 7.3.11-1\nmesa 1:26.0-2\n") as run:
            self.assertEqual(
                pacman.installed_versions(Path("/mnt")),
                {"linux-big73": "7.3.11-1", "mesa": "1:26.0-2"},
            )
        self.assertEqual(run.call_args.args[0], ["pacman", "--root", "/mnt", "-Q"])
        self.assertEqual(run.call_args.kwargs["env"]["LC_ALL"], "C")

    def test_system_without_packages_was_not_read(self):
        with answered(0, ""), self.assertRaises(CommandError):
            pacman.installed_versions()

    def test_first_repository_wins(self):
        """pacman -S takes a package from the first repository that has it."""
        listing = (
            "big-testing mesa 26.1-1\n"
            "extra mesa 26.0-2 [installed: 26.0-1]\n"
            "extra zlib 1.3-2 [installed]\n"
        )
        config = Path("/tmp/offline.conf")
        with answered(0, listing) as run:
            packages, errors = pacman.repositories(config=config)
        self.assertEqual(
            packages,
            {
                "mesa": RepositoryPackage("26.1-1", "big-testing"),
                "zlib": RepositoryPackage("1.3-2", "extra"),
            },
        )
        self.assertEqual(errors, [])
        self.assertEqual(
            run.call_args.args[0], ["pacman", "--config", str(config), "-Sl"]
        )

    def test_partial_read_is_told(self):
        missing = "warning: database file for 'core' does not exist (use '-Sy')\n"
        for stderr, partial in (
            (missing, True),
            ("error: could not open file /sync/core.db: Unrecognized archive\n", True),
            ("warning: config file /etc/pacman.conf, line 9: directive 'X'\n", False),
        ):
            with self.subTest(stderr=stderr), answered(0, "extra zlib 1.3-2\n", stderr):
                answer = pacman.repositories(config=Path("/tmp/offline.conf"))
                self.assertEqual(list(answer.packages), ["zlib"])
                self.assertEqual(bool(answer.errors), partial)

    def test_file_owner(self):
        with answered(0, "linux-big73\n") as run:
            image = Path("/usr/lib/modules/7.3.11-1-big/vmlinuz")
            self.assertEqual(pacman.file_owner(image), "linux-big73")
        self.assertEqual(run.call_args.args[0], ["pacman", "-Qqo", str(image)])
        with answered(1, "", "error: No package owns /boot/vmlinuz\n"):
            self.assertEqual(pacman.file_owner(Path("/boot/vmlinuz")), "")

    def test_removal_breaks_reads_the_dry_run(self):
        broken = (
            ":: removing nvidia-470xx-utils breaks dependency "
            "'nvidia-470xx-utils' required by opencl-nvidia-470xx\n"
            ":: removing nvidia-470xx-utils breaks dependency "
            "'nvidia-utils>=470' required by cuda\n"
        )
        packages = ["nvidia-470xx-utils"]
        with answered(1, broken, "error: failed to prepare transaction\n") as run:
            self.assertEqual(
                pacman.removal_breaks(packages, Path("/mnt")),
                {"opencl-nvidia-470xx", "cuda"},
            )
        self.assertEqual(
            run.call_args.args[0],
            ["pacman", "--root", "/mnt", "-Rp", "--print-format", "%n", "--"]
            + packages,
        )
        with answered(0, "nvidia-470xx-utils\n"):
            self.assertEqual(pacman.removal_breaks(packages), set())

    def test_removal_takes_the_dependencies_only_it_needs(self):
        with answered(0, "brlaser\ncups-filters\n"):
            self.assertIn("cups-filters", pacman.removal_with_dependencies(["brlaser"]))
        with answered(1, "", "error: target not found: brlaser\n"):
            self.assertEqual(pacman.removal_with_dependencies(["brlaser"]), ["brlaser"])

    def test_install_error(self):
        conflict = (
            "error: failed to prepare transaction (could not satisfy dependencies)\n"
            ":: unable to satisfy dependency 'linux-big=7.2.7-2' required by x\n"
        )
        for answer, error in (
            (answered(0, "linux-big 7.2.7-3\n"), None),
            (answered(1, "", conflict), conflict.strip()),
            (answered(1, "", ""), ""),
            (failing(OSError("gone")), "gone"),
        ):
            with self.subTest(error=error), answer:
                self.assertEqual(pacman.install_error(["linux-big"]), error)

    def test_repository_files(self):
        answer = (
            "mesa 1:26.0-2 https://mirror.test/extra/mesa-1:26.0-2-x86_64.pkg.tar.zst\n"
            "zlib 1.3-2 file:///var/cache/pacman/pkg/zlib-1.3-2-x86_64.pkg.tar.zst\n"
        )
        with answered(0, answer):
            files = pacman.repository_files(["mesa", "zlib"])
        self.assertEqual(
            files,
            {
                "mesa": PackageFile(
                    "1:26.0-2",
                    "https://mirror.test/extra/mesa-1:26.0-2-x86_64.pkg.tar.zst",
                ),
                "zlib": PackageFile(
                    "1.3-2", "/var/cache/pacman/pkg/zlib-1.3-2-x86_64.pkg.tar.zst"
                ),
            },
        )


class TestPackageLists(unittest.TestCase):
    def test_read_once_until_refresh(self):
        lists = pacman.PackageLists()
        with (
            patch.object(
                pacman, "installed_versions", side_effect=[{"a": "1"}, {"a": "2"}]
            ),
            patch.object(
                pacman,
                "repositories",
                side_effect=[pacman.Repositories({}, []), pacman.Repositories({}, [])],
            ) as repositories,
        ):
            self.assertEqual([lists.installed()["a"] for _ in range(2)], ["1", "1"])
            lists.repositories()
            lists.repositories()
            self.assertEqual(repositories.call_count, 1)
            lists.refresh()
            self.assertEqual(lists.installed()["a"], "2")
            lists.repositories()
            self.assertEqual(repositories.call_count, 2)

    def test_failed_and_partial_reads_are_asked_again(self):
        lists = pacman.PackageLists()
        whole = pacman.Repositories({"mesa": RepositoryPackage("1", "extra")}, [])
        partial = pacman.Repositories({}, ["error: extra.db"])
        with patch.object(
            pacman, "repositories", side_effect=[CommandError("x"), partial, whole]
        ):
            with self.assertRaises(CommandError):
                lists.repositories()
            self.assertEqual(lists.repositories(), partial)
            self.assertEqual(lists.repositories(), whole)


class TestSyncAge(unittest.TestCase):
    def test_uses_last_sync_from_log(self):
        with TemporaryDirectory() as directory:
            sync = Path(directory) / "sync"
            sync.mkdir()
            old = time.time() - 40 * 86400
            os.utime(sync, (old, old))
            log = Path(directory) / "pacman.log"
            recent = time.strftime(
                "%Y-%m-%dT%H:%M:%S-0300", time.localtime(time.time() - 2 * 86400)
            )
            log.write_text(
                "[2020-01-01T10:00:00-0300] [PACMAN] synchronizing package lists\n"
                f"[{recent}] [PACMAN] synchronizing package lists\n"
            )
            with (
                patch.object(pacman, "_SYNC_DIR", sync),
                patch.object(pacman, "_LOG", log),
            ):
                age = pacman.last_sync_age_days()
        self.assertAlmostEqual(age, 2, delta=0.1)

    def test_unknown_when_nothing_readable(self):
        with (
            patch.object(pacman, "_SYNC_DIR", Path("/nonexistent/sync")),
            patch.object(pacman, "_LOG", Path("/nonexistent/pacman.log")),
        ):
            self.assertIsNone(pacman.last_sync_age_days())
