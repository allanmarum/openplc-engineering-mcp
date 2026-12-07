"""Staged POU transactions with an on-disk recovery guard.

A transaction serializes MCP operations in one process. It is not a
cross-process lock and does not provide atomic visibility of multiple files.
The record lets an operator detect an interrupted publication or rollback.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import stat
import tempfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.compiler import invalidate_diagnostics
from openplc_engineering_mcp.openplc.project import is_recognized_project_file
from openplc_engineering_mcp.openplc.recovery import (
    RECOVERY_RECORD,
    finish_metadata_recovery,
    require_recovered,
)
from openplc_engineering_mcp.openplc.workspace import authorize_pou_project


@dataclass(frozen=True)
class FileChange:
    path: str
    before: bytes | None
    after: bytes | None
    mode: int


def _safe_target(root: Path, relative: str) -> Path:
    path = PurePosixPath(relative)
    if path.is_absolute() or ".." in path.parts or path.as_posix() != relative:
        raise ToolError(f"Unsafe transaction path: {relative}")
    if not is_recognized_project_file(relative):
        raise ToolError(f"Not a current-format engineering file: {relative}")
    target = root.joinpath(*path.parts)
    try:
        if target.parent.resolve(strict=True) != target.parent or target.is_symlink():
            raise ToolError(f"Unsafe transaction target: {relative}")
    except OSError as exc:
        raise ToolError(f"Could not inspect transaction target {relative}: {exc}") from exc
    return target


def _current_bytes(root: Path, relative: str) -> bytes | None:
    target = _safe_target(root, relative)
    try:
        mode = target.lstat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        raise ToolError(f"Transaction target is not a regular file: {relative}")
    return target.read_bytes()


@contextlib.contextmanager
def _stage(target: Path, payload: bytes | None, mode: int) -> Iterator[Path | None]:
    if payload is None:
        yield None
        return
    fd, filename = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.chmod(temporary, mode)
            os.fsync(handle.fileno())
        yield temporary
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()


def _sync_directory(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _begin_recovery(root: Path, changes: list[FileChange]) -> None:
    def encoded(value: bytes | None) -> str | None:
        return None if value is None else base64.b64encode(value).decode("ascii")

    payload = {
        "version": 2,
        "operation": "pou-transaction",
        "changes": {
            change.path: {
                "before_base64": encoded(change.before),
                "after_base64": encoded(change.after),
                "mode": change.mode,
            }
            for change in changes
        },
    }
    try:
        fd = os.open(root / RECOVERY_RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        _sync_directory(root)
    except OSError as exc:
        # Even a partial record intentionally blocks unsafe operations.
        raise ToolError(f"Could not prepare POU recovery record: {exc}") from exc


def _publish(target: Path, before: bytes | None, staged: Path | None) -> None:
    if staged is None:
        target.unlink()
    elif before is None:
        # A concurrent creator must not be overwritten.
        os.link(staged, target)
    else:
        os.replace(staged, target)


def _clear_recovery(root: Path) -> None:
    finish_metadata_recovery(root)
    _sync_directory(root)


def commit_pou_changes(
    root: Path,
    snapshot: dict[str, bytes],
    changes: list[FileChange],
    read_snapshot: Callable[[], dict[str, bytes]],
    verify_pool: Callable[[], None],
) -> None:
    """Stage old/new bytes, check every scanned input, publish or roll back.

    The caller holds project_operation_lock and has verified client revisions.
    A None before/after denotes absence. Never restore over externally changed
    bytes; retain the recovery record if rollback cannot be proved.
    """
    if not changes:
        return
    if len({change.path for change in changes}) != len(changes):
        raise ToolError("Duplicate paths in POU transaction")

    def verify(expected: dict[str, bytes]) -> None:
        if authorize_pou_project(str(root)) != root:
            raise ToolError("Project root changed during POU transaction")
        if read_snapshot() != expected:
            raise ToolError("Engineering inputs changed during POU transaction; inspect again")
        verify_pool()

    expected = dict(snapshot)
    try:
        require_recovered(root)
        with contextlib.ExitStack() as stack:
            staged: list[tuple[FileChange, Path | None, Path | None]] = []
            for change in changes:
                if change.before == change.after or snapshot.get(change.path) != change.before:
                    raise ToolError(f"Invalid or stale POU transaction plan: {change.path}")
                target = _safe_target(root, change.path)
                if _current_bytes(root, change.path) != change.before:
                    raise ToolError(f"POU transaction target changed: {change.path}")
                old = stack.enter_context(_stage(target, change.before, change.mode))
                new = stack.enter_context(_stage(target, change.after, change.mode))
                staged.append((change, old, new))

            verify(expected)
            invalidate_diagnostics(str(root))
            _begin_recovery(root, changes)
            applied: list[tuple[FileChange, Path | None]] = []
            try:
                for change, old, new in staged:
                    verify(expected)
                    if _current_bytes(root, change.path) != change.before:
                        raise ToolError(f"POU transaction target changed: {change.path}")
                    target = _safe_target(root, change.path)
                    _publish(target, change.before, new)
                    applied.append((change, old))
                    if change.after is None:
                        del expected[change.path]
                    else:
                        expected[change.path] = change.after
                    _sync_directory(target.parent)
                verify(expected)
            except BaseException as exc:
                try:
                    for change, old in reversed(applied):
                        if authorize_pou_project(str(root)) != root:
                            raise ToolError("Project root changed during POU rollback")
                        if _current_bytes(root, change.path) != change.after:
                            raise ToolError(f"External change prevents rollback: {change.path}")
                        target = _safe_target(root, change.path)
                        _publish(target, change.after, old)
                        _sync_directory(target.parent)
                    for change, _ in applied:
                        if _current_bytes(root, change.path) != change.before:
                            raise ToolError(f"Could not verify rollback: {change.path}")
                    _clear_recovery(root)
                except (OSError, ToolError) as rollback_error:
                    raise ToolError(
                        f"POU transaction failed and rollback failed; project recovery required "
                        f"({RECOVERY_RECORD}): {rollback_error}"
                    ) from exc
                raise
            _clear_recovery(root)
    except OSError as exc:
        raise ToolError(f"Could not commit POU transaction: {exc}") from exc
