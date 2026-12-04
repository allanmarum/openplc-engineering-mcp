"""Shared OpenPLC CLI process execution and bounded cleanup."""

import contextlib
import os
import shutil
import signal
import subprocess
import threading

from mcp.server.mcpserver.exceptions import ToolError

_REAP_GRACE_SECONDS = 10


def resolve_cli() -> str:
    # Resolve through PATH extensions so Windows `.cmd` shims are executable;
    # CreateProcess does not apply PATHEXT resolution to a bare program name.
    executable = shutil.which("openplc-cli")
    if executable is None:
        raise ToolError("openplc-cli was not found on PATH")
    return executable


def _terminate_process_tree(process: subprocess.Popen) -> None:
    """Best-effort termination of the CLI process and all its descendants.

    ``Popen.kill()`` reaches only the direct child, so a hanging CLI tree needs a
    group kill on POSIX (the child was started in its own session, so its pid is
    the process-group id even after the child itself has exited and left
    descendants behind) and ``taskkill /T`` on Windows. Killing an already-dead
    target is a suppressed no-op, so this stays safe to call from both the worker
    thread and the cancellation path.
    """
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=_REAP_GRACE_SECONDS,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)


def _reap_terminated(process: subprocess.Popen) -> None:
    """Bound cleanup after termination: reap the direct child without waiting on pipes.

    ``communicate()`` would wait for pipe EOF, which a surviving descendant that
    inherited the CLI's stdout/stderr can delay indefinitely. ``wait()`` depends
    only on the direct child. The pipe handles are released once the terminated
    tree's EOF unblocks communicate's internal reader threads; closing the text
    streams here instead would block behind those very threads.
    """
    with contextlib.suppress(Exception):
        process.wait(timeout=_REAP_GRACE_SECONDS)
    with contextlib.suppress(Exception):
        process.kill()
    with contextlib.suppress(Exception):
        process.wait(timeout=_REAP_GRACE_SECONDS)


class CliProcessHandle:
    """Bridges the async cancellation path and the worker thread running the CLI.

    The abandoned worker thread cannot be interrupted, so cancellation must
    terminate the process tree from the async side. The lock makes "register"
    (worker thread) and "abandon" (cancellation) race-free: whichever runs second
    observes the other's state and can terminate the tree.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None
        self._abandoned = False

    def register(self, process: subprocess.Popen) -> bool:
        """Adopt a freshly spawned CLI process; return whether it is already abandoned."""
        with self._lock:
            self._process = process
            return self._abandoned

    @property
    def abandoned(self) -> bool:
        with self._lock:
            return self._abandoned

    def abandon(self) -> None:
        """Mark the run abandoned and terminate whatever process tree exists."""
        with self._lock:
            self._abandoned = True
            process = self._process
        if process is not None:
            _terminate_process_tree(process)


def run_cli(
    command: list[str], timeout: int, *, operation: str, handle: CliProcessHandle | None = None
) -> tuple[int, str, str]:
    """Run one bounded CLI command and terminate its process tree on interruption."""
    try:
        if os.name == "nt":
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
        else:
            # A dedicated session makes the CLI process group killable as a whole.
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
    except FileNotFoundError as exc:
        raise ToolError("openplc-cli was not found on PATH") from exc
    except OSError as exc:
        raise ToolError(f"Could not run openplc-cli: {exc}") from exc

    if handle is not None and handle.register(process):
        # Cancellation arrived before the worker thread could wait on the process.
        _terminate_process_tree(process)
        _reap_terminated(process)
        raise ToolError(f"openplc-cli {operation} was interrupted before it could run")
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        _terminate_process_tree(process)
        _reap_terminated(process)
        raise ToolError(f"openplc-cli {operation} timed out after {timeout} seconds") from exc
    except BaseException:
        # Cancellation or abandonment of the wait must not orphan the CLI tree.
        _terminate_process_tree(process)
        _reap_terminated(process)
        raise
    if handle is not None and handle.abandoned:
        # The wait was abandoned while it ran; the caller already stopped waiting,
        # so clean up and report nothing that could be mistaken for a result.
        _terminate_process_tree(process)
        _reap_terminated(process)
        raise ToolError(f"openplc-cli {operation} was interrupted")
    return process.returncode, stdout, stderr
