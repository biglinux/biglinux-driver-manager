"""core.pamac: Pamac in the terminal."""

import os
import signal
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from core import gpu_cli


class TestRun(unittest.TestCase):
    def test_ctrl_c_lets_pamac_answer(self):
        # Ctrl+C reaches the whole foreground group; Pamac takes its time to
        # cancel, and the command line waits for its exit code.
        with TemporaryDirectory() as t:
            stub = Path(t) / "fake-pamac"
            stub.write_text(
                "#!/bin/bash\n"
                "trap 'kill $!; sleep 1; echo canceled; exit 3' INT\n"
                "echo ready\n"
                "sleep 30 & wait\n"
            )
            stub.chmod(0o755)
            core = Path(gpu_cli.__file__).resolve().parent.parent
            code = (
                "import sys; sys.path.insert(0, sys.argv[1]);"
                "from core import pamac; pamac.PAMAC = sys.argv[2];"
                "pamac.refuse_root = lambda: None;"
                "sys.exit(pamac.run([]))"
            )
            child = subprocess.Popen(
                [sys.executable, "-c", code, str(core), str(stub)],
                stdout=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            for line in child.stdout:
                if "ready" in line:
                    break
            else:
                child.wait(timeout=20)
                self.fail("fake Pamac never started")
            os.killpg(child.pid, signal.SIGINT)
            out, _ = child.communicate(timeout=20)
        self.assertIn("canceled", out)
        self.assertEqual(child.returncode, 3)
