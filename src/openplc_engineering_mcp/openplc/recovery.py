"""Persistent fail-closed guard for interrupted engineering transactions."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

RECOVERY_RECORD = ".openplc-mcp-recovery.json"


def recovery_required(root: Path) -> bool:
    """Treat any record, including a dangling symlink or partial file, as blocking."""
    try:
        (root / RECOVERY_RECORD).lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ToolError(f"Could not check project recovery state: {exc}") from exc
    return True


def require_recovered(root: Path) -> None:
    if recovery_required(root):
        raise ToolError(
            f"Project recovery required: inspect {RECOVERY_RECORD} and restore the recorded engineering files "
            "before further writes, compilation, clone or export"
        )


def begin_metadata_recovery(
    root: Path, project_raw: bytes, library_raw: bytes | None, expected_hash: str
) -> None:
    """Record original bytes before publication; never overwrite another record."""
    files = {"project.json": base64.b64encode(project_raw).decode("ascii")}
    if library_raw is not None:
        files["library.json"] = base64.b64encode(library_raw).decode("ascii")
    payload = json.dumps(
        {"version": 1, "expected_content_hash": expected_hash, "original_bytes_base64": files},
        indent=2,
    ) + "\n"
    try:
        fd = os.open(root / RECOVERY_RECORD, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
    except FileExistsError as exc:
        raise ToolError(f"Project recovery required: {RECOVERY_RECORD} already exists") from exc
    except OSError as exc:
        # A partial record is intentionally retained. No metadata was published.
        raise ToolError(f"Could not prepare metadata recovery record: {exc}") from exc


def finish_metadata_recovery(root: Path) -> None:
    """Clear the guard only after publication or verified rollback completes."""
    try:
        (root / RECOVERY_RECORD).unlink()
    except OSError as exc:
        raise ToolError(f"Project recovery required: could not clear {RECOVERY_RECORD}: {exc}") from exc
