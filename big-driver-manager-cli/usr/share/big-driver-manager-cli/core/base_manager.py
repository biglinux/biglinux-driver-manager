"""
Big Driver Manager - Base Manager

Shared base of the managers (Kernel, Mesa, drivers): the interface's package
changes open Pamac in its own window, and the few root requests of the command
line (``gpu configure``, the live session's ``gpu install``) run through
pkexec. Both run off the main loop and report through callbacks.
"""

import inspect
import os
import re
import selectors
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from typing import ClassVar

from core.constants import STATUS_UPDATE_INTERVAL
from core.i18n import _
from core.logging_config import get_logger
from core.privileged import (
    PACMAN,
    PrivilegedRequestError,
    cli_command,
    validate_packages,
)
from core.subprocess_env import subprocess_env

_logger = get_logger("BaseManager")

PAMAC_INSTALLER = "pamac-installer"
# pacman renames an entry here for every package it installs, updates or removes.
_PACMAN_LOCAL_DB = "/var/lib/pacman/local"
# A package file, in a repository or in pacman's cache, as pacman -Sp finds
# it: pamac-installer writes it again even at the version installed.
_PACKAGE_FILE_RE = re.compile(r"(?:https?://|/)\S+\.pkg\.tar\.(?:zst|xz)")


class BaseManager:
    """Base class for package/kernel/mesa managers with shared functionality."""

    def __init__(self, *, thread_launcher: Callable | None = None):
        """Initialize the base manager.

        Args:
            thread_launcher: Optional callable(target, args) that starts work
                asynchronously. Defaults to launching a daemon thread.
        """
        self._last_output_lines: list[str] = []
        # User-facing hint for the last failed operation (see _ERROR_SUGGESTIONS)
        self.last_error_hint: str | None = None
        self._thread_launcher = thread_launcher or self._default_launcher

    def _default_launcher(self, target: Callable, args: tuple) -> None:
        threading.Thread(
            target=self._report_errors, args=(target, args), daemon=True
        ).start()

    def _report_errors(self, target: Callable, args: tuple) -> None:
        """Run *target*; an error ends the operation as failed, or whoever
        waits for its complete_callback would wait forever."""
        try:
            target(*args)
        except Exception as error:
            _logger.exception("%s failed", target.__name__)
            callbacks = inspect.signature(target).bind(*args).arguments
            self.last_error_hint = f"{type(error).__name__}: {error}"
            self._output(
                callbacks.get("output_callback"),
                _("Error: {}").format(self.last_error_hint),
            )
            complete_callback = callbacks.get("complete_callback")
            if complete_callback:
                complete_callback(False)

    def run_pamac_installer(
        self,
        install: Sequence[str] = (),
        remove: Sequence[str] = (),
        build: Sequence[str] = (),
        status_callback: Callable | None = None,
        output_callback: Callable | None = None,
        complete_callback: Callable | None = None,
    ) -> None:
        """Open ``pamac-installer`` for one transaction and wait for it.

        Pamac reviews the transaction, asks whatever it needs and applies it
        as the user's own request; ``complete_callback(True)`` only when it
        did.
        """
        self._thread_launcher(
            self._pamac_transaction,
            (
                list(install),
                list(remove),
                list(build),
                status_callback,
                output_callback,
                complete_callback,
            ),
        )

    def _pamac_transaction(
        self,
        install: list[str],
        remove: list[str],
        build: list[str],
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
        configure_gpu: bool = False,
    ) -> None:
        """The transaction, and with ``configure_gpu`` then ``gpu configure``
        as root: at once when there is nothing for Pamac to do."""
        self.last_error_hint = None
        applied = True
        if install or remove or build:
            applied = self._wait_for_pamac(
                install, remove, build, status_callback, output_callback
            )
        if applied and configure_gpu:

            def configured(success: bool) -> None:
                if not success:
                    self.last_error_hint = _(
                        "Setting up the graphics driver failed: run "
                        "'big-drivers gpu configure' as administrator to finish."
                    )
                if complete_callback:
                    complete_callback(success)

            self._run_command(
                cli_command(["gpu", "configure"]),
                status_callback,
                output_callback,
                configured,
                _("Graphics driver setup"),
            )
            return
        if complete_callback:
            complete_callback(applied)

    def _wait_for_pamac(
        self,
        install: list[str],
        remove: list[str],
        build: list[str],
        status_callback: Callable | None,
        output_callback: Callable | None,
    ) -> bool:
        names = [
            *(p for p in install if not _PACKAGE_FILE_RE.fullmatch(p)),
            *remove,
            *build,
        ]
        try:
            if names:
                validate_packages(names)
        except PrivilegedRequestError as error:
            self._output(output_callback, _("Error: {}").format(error))
            return False
        pamac = shutil.which(PAMAC_INSTALLER)
        if not pamac:
            self.last_error_hint = _(
                "pamac-installer was not found: install the pamac-gtk package."
            )
            self._output(output_callback, self.last_error_hint)
            return False
        cmd = [pamac, *install]
        if remove:
            cmd += ["--remove", *remove]
        if build:
            cmd += ["--build", *build]
        self._output(output_callback, _("Command: {}").format(" ".join(cmd)))
        self._status(
            status_callback,
            _(
                "Continue in the Pamac window: it shows what will change and "
                "asks before changing anything."
            ),
        )
        before = os.stat(_PACMAN_LOCAL_DB).st_mtime_ns
        try:
            # A window of the user's own session, in the user's language.
            returncode = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, check=False
            ).returncode
        except OSError as error:
            _logger.error("Failed to launch pamac-installer: %s", error)
            self._output(output_callback, _("Error: {}").format(error))
            return False
        if returncode != 0:
            # A driver whose module does not compile stays installed.
            if os.stat(_PACMAN_LOCAL_DB).st_mtime_ns != before:
                self.last_error_hint = _(
                    "Pamac installed or removed packages, but a later step "
                    "failed: its window told which. What was installed may "
                    "not work."
                )
            else:
                self.last_error_hint = _(
                    "Pamac did not apply the changes: they were cancelled in its "
                    "window or failed there."
                )
            self._output(
                output_callback,
                _("pamac-installer finished with exit code {}.").format(returncode),
            )
            return False
        return True

    def _repository_files(
        self, packages: list[str], output_callback: Callable | None
    ) -> list[str] | None:
        """The files of *packages* at the version installed, from pacman -Sp,
        which needs no root: a repository URL, or a path in pacman's cache.
        Given names, pamac-installer skips what is installed; given these, it
        writes them again in its reviewed transaction. None when a
        repository has another version: writing that one alone would be a
        partial upgrade: update the system first."""

        def pacman(*options: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                [PACMAN, *options, "--", *packages],
                capture_output=True,
                text=True,
                timeout=60,
                env=subprocess_env(),
                check=False,
            )

        try:
            validate_packages(packages)
            listed = pacman("-Sp", "--print-format", "%n %v %l")
            installed = pacman("-Q")
        except (PrivilegedRequestError, OSError, subprocess.TimeoutExpired) as error:
            self._output(output_callback, _("Error: {}").format(error))
            return None
        if installed.returncode != 0:
            self.last_error_hint = installed.stderr.strip() or _(
                "The repositories did not list the driver's packages."
            )
            return None
        versions = dict(line.split()[:2] for line in installed.stdout.splitlines())
        files, newer = [], []
        for line in listed.stdout.splitlines():
            name, version, location = (line.split() + ["", "", ""])[:3]
            location = location.removeprefix("file://")
            if name not in versions:
                continue
            if versions[name] != version:
                newer.append(name)
            elif _PACKAGE_FILE_RE.fullmatch(location):
                files.append(location)
        if newer:
            self.last_error_hint = _(
                "The repositories have newer versions of {}: update the system "
                "first, then repair the driver."
            ).format(" ".join(newer))
        elif listed.returncode != 0 or len(files) < len(packages):
            self.last_error_hint = listed.stderr.strip() or _(
                "The repositories did not list the driver's packages."
            )
        else:
            return files
        self._output(output_callback, self.last_error_hint)
        return None

    def run_cli_command(
        self,
        args: list[str],
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
        operation_name: str,
    ) -> None:
        """Run a big-driver-manager-cli request as root (e.g. ``["gpu",
        "configure"]``) in the background, its output and result reported
        through the callbacks."""
        self._thread_launcher(
            self._run_command,
            (
                cli_command(args),
                status_callback,
                output_callback,
                complete_callback,
                operation_name,
            ),
        )

    # Retry delays (in seconds) for transient pacman errors (e.g. db.lck)
    _RETRY_DELAYS = (5, 10)

    def _run_command(
        self,
        cmd: list[str],
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
        operation_name: str,
    ) -> None:
        """Run *cmd*, retrying up to 2 times with increasing delays while
        pacman finds its database locked, and report the result."""
        self.last_error_hint = None
        returncode = 1
        for attempt in range(1 + len(self._RETRY_DELAYS)):
            returncode = self._run_single_attempt(
                cmd, attempt, status_callback, output_callback, operation_name
            )
            if returncode is None:
                # Exception occurred — already reported
                if complete_callback:
                    complete_callback(False)
                return
            if returncode == 0 or not self._is_retryable_error():
                break
            if attempt < len(self._RETRY_DELAYS):
                delay = self._RETRY_DELAYS[attempt]
                self._output(
                    output_callback,
                    _("Database locked. Retrying in {} seconds...").format(delay),
                )
                self._status(
                    status_callback, _("Waiting {} s before retry...").format(delay)
                )
                time.sleep(delay)
                self._output(
                    output_callback,
                    _("Retry attempt {} of {}...").format(
                        attempt + 1, len(self._RETRY_DELAYS)
                    ),
                )

        self._report_result(
            returncode,
            operation_name,
            status_callback,
            output_callback,
            complete_callback,
        )

    def _run_single_attempt(
        self,
        cmd: list[str],
        attempt: int,
        status_callback: Callable | None,
        output_callback: Callable | None,
        operation_name: str,
    ) -> int | None:
        """Execute one attempt of the command.

        Returns its exit code, or None when it could not be started.
        """
        if attempt == 0:
            self._output(output_callback, _("Starting {}...").format(operation_name))
            self._output(output_callback, _("Command: {}").format(" ".join(cmd)))
        self._status(status_callback, _("Starting {}...").format(operation_name))

        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=subprocess_env(),
            )
            self._read_process_output(process, status_callback, output_callback)
            return process.wait()

        except Exception as e:  # noqa: BLE001 - any failure is shown to the user
            error_msg = _("Error: {}").format(str(e))
            self._status(status_callback, error_msg)
            self._output(output_callback, error_msg)
            return None

    def _is_retryable_error(self) -> bool:
        """Check if the last error was a transient database lock."""
        combined = " ".join(self._last_output_lines).lower()
        return "unable to lock database" in combined

    def _read_process_output(
        self,
        process: subprocess.Popen,
        status_callback: Callable | None,
        output_callback: Callable | None,
    ) -> None:
        """Read process stdout line by line, updating status and output.

        Waits on the pipe itself, so a command silent for longer than
        STATUS_UPDATE_INTERVAL is reported as still working; raw reads keep
        no line in a buffer the wait cannot see.
        """
        self._last_output_lines = []
        status_text: str | None = None
        if not process.stdout:
            return

        def handle(raw: bytes) -> None:
            nonlocal status_text
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                return
            self._output(output_callback, line)
            self._last_output_lines.append(line)
            # Keep only last 50 lines to bound memory
            if len(self._last_output_lines) > 50:
                self._last_output_lines.pop(0)
            parsed_text = self._parse_status(line)
            if parsed_text and parsed_text != status_text:
                status_text = parsed_text
                self._status(status_callback, status_text)

        fd = process.stdout.fileno()
        pending = b""
        with selectors.DefaultSelector() as selector:
            selector.register(fd, selectors.EVENT_READ)
            while True:
                if not selector.select(timeout=STATUS_UPDATE_INTERVAL):
                    self._output(output_callback, _("Still working..."))
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                *lines, pending = (pending + chunk).split(b"\n")
                for raw in lines:
                    handle(raw)
        handle(pending)

    def _report_result(
        self,
        returncode: int,
        operation_name: str,
        status_callback: Callable | None,
        output_callback: Callable | None,
        complete_callback: Callable | None,
    ) -> None:
        """Report operation result to callbacks."""
        if returncode == 0:
            self._status(status_callback, _("{} complete!").format(operation_name))
            self._output(
                output_callback,
                _("{} completed successfully.").format(operation_name),
            )
            if complete_callback:
                complete_callback(True)
        else:
            self._status(status_callback, _("{} failed.").format(operation_name))
            self._output(
                output_callback,
                _("{} failed (exit code: {})").format(operation_name, returncode),
            )
            self._suggest_error_recovery(output_callback)
            if complete_callback:
                complete_callback(False)

    # pacman's errors mapped to suggestions. Only pacman's own output matches,
    # which only live media produce: elsewhere Pamac runs in its own window.
    # The first match wins, and pacman puts the cause after "failed to commit
    # transaction": that entry stays last.
    _ERROR_SUGGESTIONS: ClassVar[list[tuple[str, str]]] = [
        (
            "target not found",
            _(
                "Package not available in the enabled repositories. "
                "It may come from the AUR, belong to a disabled repository "
                "(such as multilib), or the package database may be outdated.\n"
                "Suggestion: Update the whole system with 'sudo pacman -Syu' "
                "and try again."
            ),
        ),
        (
            "conflicting files",
            _(
                "Some files from this package already exist on the system.\n"
                "Suggestion: Check which package owns the file with "
                "'pacman -Qo <file_path>' and resolve the conflict."
            ),
        ),
        (
            "could not satisfy dependencies",
            _(
                "Required dependencies could not be resolved.\n"
                "Suggestion: Update the full system first with 'sudo pacman -Syu'."
            ),
        ),
        (
            "signature from .* is unknown trust",
            _(
                "Package signature could not be verified.\n"
                "Suggestion: Update your keyrings with "
                "'sudo pacman -S archlinux-keyring manjaro-keyring'."
            ),
        ),
        (
            "unable to lock database",
            _(
                "The package database is locked by another process.\n"
                "If no other package manager is running, "
                "remove the lock with 'sudo rm /var/lib/pacman/db.lck'."
            ),
        ),
        (
            "no space left on device",
            _(
                "Not enough disk space to complete the operation.\n"
                "Suggestion: Free space by clearing the package cache "
                "with 'sudo pacman -Scc'."
            ),
        ),
        (
            "failed retrieving file",
            _(
                "Could not download required files.\n"
                "Suggestion: Check your internet connection. "
                "If the problem persists, try updating your mirror list."
            ),
        ),
        (
            "invalid or corrupted package",
            _(
                "A downloaded package is corrupted.\n"
                "Suggestion: Clear the cache with 'sudo pacman -Scc' "
                "and try again."
            ),
        ),
        (
            "failed to commit transaction",
            _(
                "A conflict prevented the operation from completing.\n"
                "Suggestion: Clean the cache and update with "
                "'sudo pacman -Scc' followed by 'sudo pacman -Syyu'."
            ),
        ),
    ]

    def _suggest_error_recovery(self, output_callback: Callable | None) -> None:
        """Check collected output for known error patterns and suggest fixes.

        The matched suggestion is also kept in ``last_error_hint`` so the UI
        can show the real cause instead of a generic failure message.
        """
        combined = " ".join(self._last_output_lines).lower()
        for pattern, suggestion in self._ERROR_SUGGESTIONS:
            if re.search(pattern, combined):
                self.last_error_hint = suggestion
                self._output(output_callback, f"💡 {suggestion}")
                return

    # Keyword → status of the pacman phase a line belongs to
    _STATUS_KEYWORDS: ClassVar[list[tuple[str, str]]] = [
        ("generating grub configuration", _("Generating GRUB configuration...")),
        ("running post-transaction hooks", _("Running post-transaction hooks...")),
        ("installing", _("Installing packages...")),
        ("removing", _("Removing packages...")),
        ("checking for file conflicts", _("Checking for file conflicts...")),
        ("checking dependencies", _("Checking dependencies...")),
        ("synchronizing package databases", _("Synchronizing package databases...")),
    ]

    def _parse_status(self, line: str) -> str | None:
        """The status a line of pacman output announces, or None."""
        line_lower = line.lower()
        if "download" in line_lower:
            return _("Downloading packages...")
        for keyword, label in self._STATUS_KEYWORDS:
            if keyword in line_lower:
                return label
        return None

    def _status(self, callback: Callable | None, text: str) -> None:
        if callback:
            callback(text)

    def _output(self, callback: Callable | None, text: str) -> None:
        if callback:
            callback(text)
