"""core.lts_kernels: kernel.org's list, the kept one, and the shipped one."""

import io
import json
import os
import time
import unittest
from http.client import BadStatusLine
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from core import lts_kernels


def release(moniker, version, iseol=False):
    return {"moniker": moniker, "version": version, "iseol": iseol}


# The fields used, as https://www.kernel.org/releases.json has them.
RELEASES = json.dumps(
    {
        "releases": [
            release("mainline", "7.4"),
            release("stable", "7.3.11"),
            release("longterm", "6.18.71"),
            release("longterm", "6.6.166"),
            release("longterm", "5.15.227", iseol=True),
            release("linux-next", "next-20261229"),
        ]
    }
).encode()


class TestLtsSeries(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        environment = patch.dict(os.environ, {"XDG_CACHE_HOME": directory.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.cache = Path(directory.name) / "big-driver-manager/lts_versions.json"

    def ask(self, answer):
        """The series, and whether kernel.org was asked."""
        served = {"side_effect": answer}
        if isinstance(answer, bytes):
            served = {"return_value": io.BytesIO(answer)}
        with patch("urllib.request.urlopen", **served) as urlopen:
            lts_kernels.lts_series()
            self.assertFalse(urlopen.called, "a list on screen waits for nothing")
            lts_kernels.refresh()
            return lts_kernels.lts_series(), urlopen.called

    def keep(self, text, days_old=0):
        self.cache.parent.mkdir(exist_ok=True)
        self.cache.write_text(text)
        then = time.time() - days_old * 86400
        os.utime(self.cache, (then, then))

    def test_only_maintained_longterm_series(self):
        self.assertEqual(self.ask(RELEASES), (["618", "66"], True))

    def test_asked_again_only_after_a_week(self):
        self.ask(RELEASES)
        self.assertEqual(self.ask(OSError("offline")), (["618", "66"], False))
        self.keep('["612"]', days_old=8)
        self.assertEqual(self.ask(RELEASES), (["618", "66"], True))

    def test_offline_keeps_the_last_list(self):
        self.keep('["612"]', days_old=400)
        self.assertEqual(self.ask(OSError("offline")), (["612"], True))

    def test_useless_answers_give_the_shipped_list(self):
        for answer in (
            OSError("offline"),
            b"<html>Sign in to the hotel network</html>",
            b"[]",
            b'{"releases": [{"moniker": "longterm"}]}',
            b'{"releases": [{"moniker": "longterm", "version": null, "iseol": false}]}',
            b'{"releases": []}',
            BadStatusLine("a portal that is not HTTP"),
        ):
            with self.subTest(answer=answer):
                self.assertEqual(self.ask(answer)[0], ["618", "612", "66", "61"])

    def test_damaged_cache_is_fetched_again(self):
        for text in ('["618", "6', '{"618": 1}', "[618]"):
            with self.subTest(text=text):
                self.keep(text)
                self.assertEqual(self.ask(RELEASES), (["618", "66"], True))
