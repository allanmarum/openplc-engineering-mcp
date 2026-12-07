"""Authorized workspace roots and safe lifecycle path resolution.

Lifecycle operations (create, metadata update, clone, export, import) only
consume sources and write destinations under roots listed in
``OPENPLC_MCP_WORKSPACE_ROOTS`` (``os.pathsep``-separated absolute paths).
Unset or empty configuration default-denies those operations.
Read-only inspection tools are unchanged and do not consult this policy.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

_WORKSPACE_ROOTS_ENV = "OPENPLC_MCP_WORKSPACE_ROOTS"
_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def authorized_roots() -> list[Path]:
    """Return resolved authorized lifecycle roots from the environment.

    Empty entries are ignored. Each entry is expanded and resolved. Invalid or
    non-absolute entries raise a tool error so misconfiguration is explicit.
    """
    raw = os.environ.get(_WORKSPACE_ROOTS_ENV, "")
    roots: list[Path] = []
    for part in raw.split(os.pathsep):
        candidate = part.strip()
        if not candidate:
            continue
        path = Path(candidate).expanduser()
        if not path.is_absolute():
            raise ToolError(
                f"{_WORKSPACE_ROOTS_ENV} entries must be absolute paths; got {candidate!r}"
            )
        try:
            roots.append(path.resolve())
        except OSError as exc:
            raise ToolError(f'Could not resolve workspace root "{candidate}": {exc}') from exc
    return roots


def require_authorized_roots() -> list[Path]:
    """Return authorized roots or fail when none are configured."""
    roots = authorized_roots()
    if not roots:
        raise ToolError(
            f"No authorized workspace roots are configured; set {_WORKSPACE_ROOTS_ENV} "
            "to one or more absolute directories before lifecycle writes"
        )
    return roots


def _is_within(root: Path, path: Path) -> bool:
    try:
        return path == root or path.is_relative_to(root)
    except (OSError, ValueError):
        return False


def require_under_roots(path: Path, roots: list[Path], *, label: str) -> Path:
    """Require that a fully resolved path lies under at least one authorized root."""
    for root in roots:
        if _is_within(root, path):
            return path
    joined = ", ".join(str(root) for root in roots) or "(none)"
    raise ToolError(f'{label} must be inside an authorized workspace root: "{path}" (roots: {joined})')


def validate_project_name(name: str) -> str:
    """Validate a project/library folder and metadata name segment."""
    if not name or not name.strip():
        raise ToolError("name must not be empty")
    name = name.strip()
    if name in {".", ".."} or any(sep in name for sep in ("/", "\\", "\0")):
        raise ToolError(f"Invalid project name: {name!r}")
    if not _PROJECT_NAME_RE.fullmatch(name):
        raise ToolError(
            "Invalid project name: use 1-64 characters starting with a letter or digit; "
            "letters, digits, dot, underscore, and hyphen are allowed"
        )
    return name


def resolve_existing_directory(path: str, *, label: str) -> Path:
    """Expand, resolve, and require an existing directory without following escapes."""
    if not path or not path.strip():
        raise ToolError(f"{label} must not be empty")
    raw = Path(path).expanduser()
    try:
        resolved = raw.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise ToolError(f'Could not resolve {label} "{path}": {exc}') from exc
    if not resolved.exists():
        raise ToolError(f'{label} does not exist: "{resolved}"')
    if not resolved.is_dir():
        raise ToolError(f'{label} is not a directory: "{resolved}"')
    return resolved


def resolve_new_destination(parent: str, name: str, *, label: str) -> Path:
    """Resolve ``parent/name`` for a create/clone/import that must not exist yet.

    The parent must already exist. The destination must not exist, must not be
    a symlink, and must stay under an authorized root even though it does not
    exist yet (the parent's resolved location is the authority).
    """
    roots = require_authorized_roots()
    parent_dir = resolve_existing_directory(parent, label=f"{label} parent")
    require_under_roots(parent_dir, roots, label=f"{label} parent")
    safe_name = validate_project_name(name)
    # Validation rejects separators; the resolved parent is the containment authority.
    destination = parent_dir / safe_name
    if destination.exists() or destination.is_symlink():
        raise ToolError(f'{label} already exists: "{destination}"')
    return destination


def resolve_new_file_destination(path: str, *, label: str) -> Path:
    """Resolve a new file path (export archive) under an authorized root."""
    roots = require_authorized_roots()
    if not path or not path.strip():
        raise ToolError(f"{label} must not be empty")
    raw = Path(path).expanduser()
    try:
        parent = raw.parent.resolve(strict=False)
    except OSError as exc:
        raise ToolError(f'Could not resolve {label} "{path}": {exc}') from exc
    if not parent.exists():
        raise ToolError(f'{label} parent does not exist: "{parent}"')
    if not parent.is_dir():
        raise ToolError(f'{label} parent is not a directory: "{parent}"')
    require_under_roots(parent, roots, label=f"{label} parent")
    # Keep the requested leaf so dangling symlinks are rejected rather than followed.
    destination = parent / raw.name
    if destination.exists() or destination.is_symlink():
        raise ToolError(f'{label} already exists: "{destination}"')
    return destination


def require_project_under_roots(project_root: Path, *, label: str) -> Path:
    """Require an existing loaded project root to lie under an authorized root."""
    roots = require_authorized_roots()
    try:
        resolved = project_root.resolve()
    except (OSError, RuntimeError) as exc:
        raise ToolError(f'Could not resolve {label}: {exc}') from exc
    return require_under_roots(resolved, roots, label=label)


def authorize_pou_project(project_path: str) -> Path:
    """Resolve and authorize a POU project before opening project metadata."""
    root = resolve_existing_directory(project_path, label="POU project")
    require_project_under_roots(root, label="POU project")
    if (root / "project.json").is_symlink():
        raise ToolError("project.json must not be a symbolic link for POU mutation")
    return root
