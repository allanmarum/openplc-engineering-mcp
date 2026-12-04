"""OpenPLC CLI compilation and process-local diagnostics."""

import json
import os
import re
import threading
from pathlib import Path
from typing import TypedDict

import anyio
import anyio.to_thread
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import cli
from openplc_engineering_mcp.openplc.project import load_project
from openplc_engineering_mcp.openplc.recovery import require_recovered

_COMPILE_TIMEOUT_SECONDS = 300
_TIMEOUT_ENV_VAR = "OPENPLC_MCP_COMPILE_TIMEOUT_SECONDS"
_LOCK_POLL_SECONDS = 0.05


class CompileResult(TypedDict):
    success: bool
    exit_code: int
    output: object | None


_CHROMIUM_LOG_LINE = re.compile(r"^\[\d+(?::\d+)?:\d+/\d+\.\d+:([A-Z]+):([^(\]]+)\(\d+\)]")

_BENIGN_CHROMIUM_SOURCES = frozenset({"bus.cc", "object_proxy.cc"})


def _is_platform_noise(line: str) -> bool:
    """Known-benign Electron noise reaches stderr without being compile diagnostics."""
    if line.startswith("File already exists at ") or line == "Skipping creation.":
        return True
    match = _CHROMIUM_LOG_LINE.match(line)
    if match is None:
        return False
    level, source = match.group(1), match.group(2)
    return level != "FATAL" and source in _BENIGN_CHROMIUM_SOURCES


_LAST_DIAGNOSTICS: dict[str, list[str]] = {}

_PROJECT_LOCKS: dict[str, threading.Lock] = {}
_PROJECT_LOCKS_GUARD = threading.Lock()


def project_operation_lock(root: Path) -> threading.Lock:
    """Return the lock serializing compilation and POU updates for one project.

    Concurrent tools run on worker threads, so without serialization a second
    compilation or an ``update_pou`` could interleave with a running compile and
    make diagnostics ownership nondeterministic. Keying by resolved project path
    keeps unrelated projects independent; read-only tools never take the lock.
    """
    with _PROJECT_LOCKS_GUARD:
        lock = _PROJECT_LOCKS.get(str(root))
        if lock is None:
            lock = threading.Lock()
            _PROJECT_LOCKS[str(root)] = lock
        return lock


def _compile_timeout() -> int:
    """Return the compile timeout in seconds, honoring the environment override."""
    raw = os.environ.get(_TIMEOUT_ENV_VAR)
    if raw is None:
        return _COMPILE_TIMEOUT_SECONDS
    try:
        timeout = int(raw)
    except ValueError:
        timeout = 0
    if timeout <= 0:
        raise ToolError(f'Invalid {_TIMEOUT_ENV_VAR} value: "{raw}"')
    return timeout


def _run_cli(
    executable: str, root: Path, timeout: int, handle: cli.CliProcessHandle | None = None
) -> tuple[int, str, str]:
    return cli.run_cli(
        [executable, "compile", str(root), "--json"], timeout, operation="compilation", handle=handle
    )


def _record_result(root: Path, returncode: int, stdout: str, stderr: str) -> CompileResult:
    _LAST_DIAGNOSTICS[str(root)] = [
        stripped
        for line in stderr.splitlines()
        if (stripped := line.strip()) and not _is_platform_noise(stripped)
    ]

    output: object | None = None
    if stdout.strip():
        try:
            output = json.loads(stdout)
        except json.JSONDecodeError as exc:
            raise ToolError("openplc-cli returned invalid JSON") from exc

    return {
        "success": returncode == 0,
        "exit_code": returncode,
        "output": output,
    }


def compile_project(project_path: str) -> CompileResult:
    """Compile an OpenPLC project and cache stderr diagnostics for this process."""
    root, _, _ = load_project(project_path)
    with project_operation_lock(root):
        try:
            require_recovered(root)
            executable = cli.resolve_cli()
            timeout = _compile_timeout()
            returncode, stdout, stderr = _run_cli(executable, root, timeout)
        except BaseException:
            # A compilation attempt that produced no new result invalidates the
            # previous one: stored diagnostics must never describe an earlier attempt.
            _LAST_DIAGNOSTICS.pop(str(root), None)
            raise
        return _record_result(root, returncode, stdout, stderr)


async def compile_project_async(project_path: str) -> CompileResult:
    """Compile an OpenPLC project, terminating the CLI tree promptly on interruption.

    The official SDK executes tools in worker threads it will not interrupt, so a
    synchronous tool would keep compiling until the timeout even after the client
    cancels the request or disconnects. This entry point keeps both waits
    cancellable: the project lock is acquired by polling at await points instead
    of blocking a worker thread, and the CLI run abandons its worker thread and
    terminates the process tree as soon as the await is cancelled. A request
    cancelled while waiting for the lock stops waiting immediately, never starts
    compiling, and disturbs neither the running operation nor its diagnostics.
    """
    root, _, _ = load_project(project_path)
    lock = project_operation_lock(root)
    acquired = False
    try:
        # A blocking acquire in a worker thread cannot be interrupted, so a
        # cancelled request would stay blocked until the running operation
        # released the lock. Polling the non-blocking acquire at await points
        # makes the wait cancellable; a sync waiter already blocked inside
        # ``with lock:`` is woken by release() and still wins the handoff. There
        # is no await between a successful acquire and ``acquired = True``, so
        # cancellation can never strand an acquired-but-untracked lock.
        while not lock.acquire(blocking=False):
            await anyio.sleep(_LOCK_POLL_SECONDS)
        acquired = True
        handle = cli.CliProcessHandle()
        try:
            require_recovered(root)
            executable = cli.resolve_cli()
            timeout = _compile_timeout()
            returncode, stdout, stderr = await anyio.to_thread.run_sync(
                lambda: _run_cli(executable, root, timeout, handle), abandon_on_cancel=True
            )
        except BaseException:
            # Cancellation, disconnection, or any other interruption: stop the
            # CLI tree now instead of waiting out the compile timeout, and drop
            # stale diagnostics like any other attempt without a new result.
            handle.abandon()
            _LAST_DIAGNOSTICS.pop(str(root), None)
            raise
        return _record_result(root, returncode, stdout, stderr)
    finally:
        if acquired:
            lock.release()


def get_diagnostics(project_path: str) -> list[str]:
    """Return diagnostics from the project's most recent completed compilation."""
    root, _, _ = load_project(project_path)
    try:
        require_recovered(root)
    except ToolError:
        _LAST_DIAGNOSTICS.pop(str(root), None)
        raise
    try:
        return _LAST_DIAGNOSTICS[str(root)]
    except KeyError as exc:
        raise ToolError("No compilation diagnostics are available for this project") from exc


def invalidate_diagnostics(project_path: str) -> None:
    """Drop cached diagnostics because the project's compiled sources changed."""
    root, _, _ = load_project(project_path)
    _LAST_DIAGNOSTICS.pop(str(root), None)
