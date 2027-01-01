"""Safety net: no test may run a privileged or system-changing command, or ask
the network.

The program drives pacman and Pamac, some of it as root. A test whose mocks
miss would run the real command on the developer's machine, so three layers
refuse it:
- Python: subprocess and os calls of a dangerous program, and ``urlopen``,
  raise ``BlockedCommandError``.
- System files: changing one raises it too.
- Child processes (shell scripts under test): stub commands come first on PATH.

None lets a query through to the machine's package database: a result that
depends on it is no result. Blocked attempts are also written to
``$BDM_BLOCKED_LOG``, for a test whose code swallows the error.
"""

import atexit
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import pytest

# Tests compare the program's English messages; gettext reads the language
# from the environment when the core is imported.
os.environ["LANGUAGE"] = "C"

# The core reads these when it is imported, too: the developer's own settings,
# logs and caches stay out of the tests.
_HOME = tempfile.mkdtemp(prefix="bdm-test-home-")
atexit.register(shutil.rmtree, _HOME, ignore_errors=True)
os.environ["XDG_CACHE_HOME"] = os.path.join(_HOME, "cache")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_HOME, "config")
os.environ["XDG_DATA_HOME"] = os.path.join(_HOME, "data")
# So does the computer's hardware.
os.environ["BDM_TEST"] = "1"
os.environ["BDM_SYS_ROOT"] = os.path.join(_HOME, "sys")

_BLOCKED = frozenset(
    {
        "pkexec",
        "sudo",
        "doas",
        "su",
        "run0",
        "pacman",
        "pamac",
        "pamac-installer",
        "mhwd",
        "systemctl",
        "systemd-run",
        "mkinitcpio",
        "modprobe",
        "grub-mkconfig",
        "update-grub",
        "reboot",
        "shutdown",
        "poweroff",
    }
)


class BlockedCommandError(RuntimeError):
    """Raised when a test tries for real what only a mock may answer."""


def _check(cmd) -> None:
    if isinstance(cmd, (str, bytes)):
        text = cmd.decode() if isinstance(cmd, bytes) else cmd
        try:
            argv = shlex.split(text)
        except ValueError:
            argv = text.split()
    else:
        argv = [os.fspath(a) for a in cmd]
    if not argv:
        return
    prog = os.path.basename(argv[0])
    if prog in ("bash", "sh", "env") and len(argv) > 1:
        # "bash -c ..." and "env X=1 pacman ..." run what they hold.
        inner = argv[2] if argv[1] == "-c" and len(argv) > 2 else None
        if inner is not None:
            for word in shlex.split(inner, posix=True) if inner else []:
                if os.path.basename(word) in _BLOCKED:
                    _refuse(argv)
            return
        rest = [a for a in argv[1:] if "=" not in a or a.startswith("-")]
        if prog == "env" and rest:
            _check(rest)
        return
    if prog in _BLOCKED:
        _refuse(argv)


def _refuse(argv) -> None:
    line = " ".join(argv)
    log = os.environ.get("BDM_BLOCKED_LOG")
    if log:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    raise BlockedCommandError(f"a test tried this for real: {line}")


_SYSTEM_DIRECTORIES = ("/boot/", "/etc/", "/run/big-driver-manager/", "/var/lib/")
_FILE_CHANGES = frozenset(
    {"os.chmod", "os.mkdir", "os.remove", "os.rename", "os.rmdir"}
)
_WRITING = os.O_WRONLY | os.O_RDWR | os.O_CREAT


def _refuse_system_changes(event: str, args: tuple) -> None:
    changes = event in _FILE_CHANGES or (event == "open" and args[2] & _WRITING)
    if changes and str(args[0]).startswith(_SYSTEM_DIRECTORIES):
        _refuse([event, str(args[0])])


sys.addaudithook(_refuse_system_changes)


_STUB = """#!/bin/sh
echo "${0##*/} $*" >> "${BDM_BLOCKED_LOG:-/dev/null}"
echo "blocked by conftest.py: ${0##*/} $*" >&2
exit 126
"""


def _install_stubs(directory: Path) -> None:
    for name in _BLOCKED:
        stub = directory / name
        stub.write_text(_STUB, encoding="utf-8")
        stub.chmod(0o755)


@pytest.fixture(autouse=True)
def _fresh_process_state():
    """What the program keeps for the life of its process, new for each test."""
    from core import devices, pacman
    from core.constants import APP_NAME

    pacman.shared_lists.cache_clear()
    devices.device_name.cache_clear()
    logger = logging.getLogger(APP_NAME)
    logger.handlers.clear()
    logger.propagate = True


@pytest.fixture(autouse=True)
def _ordinary_boot(monkeypatch):
    """A boot of an installed system with nothing wrong, whatever this
    computer's is, and what the program keeps for its boots left alone."""
    from core import (
        gpu_fallback,
        initramfs,
        kernel_packages,
        nvidia_modeset,
        pamac_window,
        running_system,
    )

    monkeypatch.setattr(pamac_window, "_PACMAN_LOCAL_DB", _HOME)
    state = Path(_HOME, "state")
    for owner, name in (
        (running_system, "LIVE_MARKER"),
        (running_system, "HOST_LIVE_MARKER"),
        (gpu_fallback, "MARKER"),
        (gpu_fallback, "NVIDIA_VULKAN_ENV"),
        (gpu_fallback, "NVIDIA_ICD"),
        (gpu_fallback, "PCI_DEVICES"),
        (initramfs, "REBUILD_OWED"),
        (kernel_packages, "MODULES_DIR"),
        (nvidia_modeset, "PARAMETER"),
    ):
        monkeypatch.setattr(owner, name, state / name)
    yield
    shutil.rmtree(state, ignore_errors=True)


@pytest.fixture(scope="session", autouse=True)
def _block_system_commands():
    """Both layers, for the whole test session."""
    stub_dir = Path(tempfile.mkdtemp(prefix="bdm-test-stubs-"))
    _install_stubs(stub_dir)
    old_path = os.environ.get("PATH", "")
    os.environ["PATH"] = f"{stub_dir}{os.pathsep}{old_path}"
    os.environ.setdefault("BDM_BLOCKED_LOG", str(stub_dir / "blocked.log"))

    originals = {
        "Popen_init": subprocess.Popen.__init__,
        "system": os.system,
        "urlopen": urllib.request.urlopen,
    }

    def guarded_popen_init(self, args, *a, **kw):
        _check(args)
        return originals["Popen_init"](self, args, *a, **kw)

    def guarded_system(command):
        _check(command)
        return originals["system"](command)

    def refused_urlopen(url, *_args, **_options):
        _refuse(["urlopen", str(url)])

    # subprocess.run/call/check_output all go through Popen.__init__
    subprocess.Popen.__init__ = guarded_popen_init
    os.system = guarded_system
    urllib.request.urlopen = refused_urlopen
    try:
        yield
    finally:
        subprocess.Popen.__init__ = originals["Popen_init"]
        os.system = originals["system"]
        urllib.request.urlopen = originals["urlopen"]
        os.environ["PATH"] = old_path
        # Kept only when it holds blocked attempts to audit.
        blocked = stub_dir / "blocked.log"
        if blocked.exists() and blocked.stat().st_size:
            print(f"\nblocked commands logged in {blocked}", file=sys.stderr)
        else:
            shutil.rmtree(stub_dir)
