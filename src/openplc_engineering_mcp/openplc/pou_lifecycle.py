"""Guarded, no-clobber POU creation for current native project layouts."""

import contextlib
import hashlib
import json
import os
import stat
import tempfile
from pathlib import Path
from typing import TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.compiler import invalidate_diagnostics, project_operation_lock
from openplc_engineering_mcp.openplc.pou_namespace import LibraryPool, check_native_namespace, library_pool
from openplc_engineering_mcp.openplc.pou_refactor import reference_changes, reidentify_source
from openplc_engineering_mcp.openplc.pou_source import serialize_source, split_source, validate_identity
from openplc_engineering_mcp.openplc.pou_transaction import FileChange, commit_pou_changes
from openplc_engineering_mcp.openplc.pous import PouContent, PouType, UpdatePouResult, read_pou
from openplc_engineering_mcp.openplc.project import list_source_files, load_project, recognized_project_files
from openplc_engineering_mcp.openplc.recovery import require_recovered
from openplc_engineering_mcp.openplc.symbols import list_symbols
from openplc_engineering_mcp.openplc.workspace import authorize_pou_project

_FOLDERS = {"program": "programs", "function": "functions", "function-block": "function-blocks"}


def _walk_error(exc: OSError) -> None:
    raise ToolError(f"Could not inspect engineering directory: {exc}") from exc


def _check_project_tree(root: Path) -> None:
    """Reject symlinked engineering paths even when inspection would omit them."""
    for name in ("project.json", "library.json", "pous", "datatypes", "devices", "hmi"):
        path = root / name
        if path.is_symlink():
            raise ToolError(f"Symbolic link in engineering tree: {path.relative_to(root)}")
        if path.is_dir():
            for current, dirs, files in os.walk(path, onerror=_walk_error):
                for entry in dirs + files:
                    child = Path(current) / entry
                    if child.is_symlink():
                        raise ToolError(f"Symbolic link in engineering tree: {child.relative_to(root)}")


def _namespace_snapshot(root: Path) -> dict[str, bytes]:
    _check_project_tree(root)
    try:
        files = set(recognized_project_files(root))
        files.update(list_source_files(root, "hmi", {".st", ".json"}))
        for folder in _FOLDERS.values():
            files.update(list_source_files(root, f"pous/{folder}", {".json"}))
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(files)}
    except OSError as exc:
        raise ToolError(f"Could not read engineering revision: {exc}") from exc


def _reject_name_collision(root: Path, name: str, snapshot: dict[str, bytes], pool: LibraryPool) -> None:
    check_native_namespace(snapshot, pool, name)
    folded = name.casefold()
    # Physical artifacts also reserve the names of malformed, unreadable POUs
    # and data types. The read-side list can deduplicate or omit them.
    for relative in snapshot:
        if relative.startswith(("pous/", "datatypes/")) and Path(relative).stem.casefold() == folded:
            raise ToolError(f'Engineering name already exists: "{name}" ({relative})')

    result = list_symbols(
        str(root),
        kinds=[
            "pou", "data_type", "global_variable_list", "global_variable",
            "elementary_type", "builtin_function", "builtin_function_block", "communication_object",
        ],
    )
    for symbol in result["symbols"]:
        if symbol["kind"] == "global_variable" and symbol["detail"].get("container") != "resource":
            continue
        if symbol["name"].casefold() == folded:
            raise ToolError(f'Engineering name already exists: "{name}" ({symbol["kind"]})')
        if symbol["kind"] == "global_variable_list" and (symbol["name"] + "_TYPE").casefold() == folded:
            raise ToolError(f'Engineering name already exists: "{name}" (GVL backing type)')


def _initial_body(name: str, language: str, body_text: str | None) -> str:
    if language not in {"ld", "fbd"}:
        return body_text or ""
    if body_text is not None:
        raise ToolError("Graphical POUs require a domain graph, not raw body text")
    # Exact empty shape of the pinned createPouObject factory (D2 baseline).
    # Nonempty domain graphs require the native node factories and signature
    # resolver. Do not accept client-supplied React Flow JSON here.
    body = (
        {"name": name, "rungs": []}
        if language == "ld"
        else {"name": name, "rung": {"comment": "", "edges": [], "nodes": []}}
    )
    return json.dumps(body, indent=2)


def _publish_new(
    root: Path, target: Path, replacement: bytes, snapshot: dict[str, bytes], pool: LibraryPool
) -> None:
    """Stage before a no-clobber publication; never overwrite another source."""
    temporary: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        temporary = Path(temp_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(replacement)
            handle.flush()
            os.fsync(handle.fileno())

        authorize_pou_project(str(root))
        require_recovered(root)
        if _namespace_snapshot(root) != snapshot:
            raise ToolError("Project changed while creating POU; inspect again before retrying")
        if library_pool() != pool:
            raise ToolError("Native library pool changed while creating POU; inspect again before retrying")
        if target.parent.resolve(strict=True) != target.parent or target.is_symlink():
            raise ToolError("POU destination is a symbolic link")
        os.link(temporary, target)
    except FileExistsError as exc:
        raise ToolError(f"POU destination already exists: {target.name}") from exc
    except OSError as exc:
        raise ToolError(f"Could not create POU: {exc}") from exc
    finally:
        if temporary is not None:
            with contextlib.suppress(OSError):
                temporary.unlink()


def create_pou(
    project_path: str,
    pou_name: str,
    pou_type: PouType,
    language: str,
    expected_absent: bool,
    declarations_text: str = "",
    body_text: str | None = None,
    return_type: str | None = None,
    documentation: str = "",
) -> UpdatePouResult:
    """Create one canonical POU with an explicit non-existence precondition."""
    if expected_absent is not True:
        raise ToolError("Creation requires expected_absent=true")
    extension = validate_identity(pou_type, language, pou_name, return_type)
    root = authorize_pou_project(project_path)
    load_project(str(root))
    with project_operation_lock(root):
        require_recovered(root)
        snapshot = _namespace_snapshot(root)
        pool = library_pool()
        _reject_name_collision(root, pou_name, snapshot, pool)
        target = root / "pous" / _FOLDERS[pou_type] / (pou_name + extension)
        if not target.parent.is_dir() or target.parent.resolve(strict=True) != target.parent:
            raise ToolError("Canonical native POU directory is missing or unsafe")
        if target.exists() or target.is_symlink():
            raise ToolError(f"POU destination already exists: {target.name}")
        source = serialize_source(
            pou_type, pou_name, language,
            declarations=declarations_text,
            body=_initial_body(pou_name, language, body_text),
            return_type=return_type,
            documentation=documentation,
        )
        try:
            replacement = source.encode("utf-8")
        except UnicodeError as exc:
            raise ToolError("POU source must be UTF-8 encodable") from exc
        _publish_new(root, target, replacement, snapshot, pool)
        invalidate_diagnostics(str(root))
        return {"name": pou_name, "content_hash": "sha256:" + hashlib.sha256(replacement).hexdigest()}


class AffectedFile(TypedDict):
    path: str
    before_hash: str | None
    after_hash: str | None


class PouMutationResult(TypedDict):
    name: str
    content_hash: str | None
    affected_files: list[AffectedFile]


def _hash(raw: bytes | None) -> str | None:
    return None if raw is None else "sha256:" + hashlib.sha256(raw).hexdigest()


def _selected_pou(
    root: Path, snapshot: dict[str, bytes], name: str, expected_content_hash: str,
) -> PouContent:
    matches = [
        path for path in snapshot
        if path.startswith("pous/") and Path(path).stem.casefold() == name.casefold()
    ]
    if len(matches) != 1:
        raise ToolError(f"POU identity is absent or ambiguous: {name}")
    target = read_pou(str(root), name)
    if target["path"] != matches[0]:
        raise ToolError(f"POU identity changed: {name}")
    if (target["content_hash"] != expected_content_hash
            or _hash(snapshot[matches[0]]) != expected_content_hash):
        raise ToolError(f"POU changed since it was read: {name}")
    if target["content"].encode("utf-8") != snapshot[matches[0]]:
        raise ToolError(f"POU read-back does not match inspected revision: {name}")
    return target


def _new_destination(
    root: Path, snapshot: dict[str, bytes], pool: LibraryPool, target: PouContent,
    new_name: str, expected_absent: bool,
) -> Path:
    if expected_absent is not True:
        raise ToolError("New POU identity requires expected_absent=true")
    envelope = split_source(target["content"], target["type"], target["name"], target["language"])
    extension = validate_identity(target["type"], target["language"], new_name, envelope.return_type)
    _reject_name_collision(root, new_name, snapshot, pool)
    destination = root / "pous" / _FOLDERS[target["type"]] / (new_name + extension)
    if not destination.parent.is_dir() or destination.parent.resolve(strict=True) != destination.parent:
        raise ToolError("Canonical native POU directory is missing or unsafe")
    if destination.exists() or destination.is_symlink():
        raise ToolError(f"POU destination already exists: {new_name}")
    return destination


def _commit(
    root: Path, snapshot: dict[str, bytes], pool: LibraryPool, changes: list[FileChange],
    name: str, new_raw: bytes | None,
) -> PouMutationResult:
    def verify_pool() -> None:
        if library_pool() != pool:
            raise ToolError("Native library pool changed during POU mutation; inspect again")

    commit_pou_changes(root, snapshot, changes, lambda: _namespace_snapshot(root), verify_pool)
    return {
        "name": name,
        "content_hash": _hash(new_raw),
        "affected_files": [
            {"path": change.path, "before_hash": _hash(change.before), "after_hash": _hash(change.after)}
            for change in changes
        ],
    }


def duplicate_pou(
    project_path: str, pou_name: str, new_name: str, expected_content_hash: str, expected_absent: bool,
) -> PouMutationResult:
    """Copy one POU, retaining the original source and all external references."""
    root = authorize_pou_project(project_path)
    load_project(str(root))
    with project_operation_lock(root):
        require_recovered(root)
        snapshot = _namespace_snapshot(root)
        target = _selected_pou(root, snapshot, pou_name, expected_content_hash)
        pool = library_pool()
        destination = _new_destination(root, snapshot, pool, target, new_name, expected_absent)
        replacement = reidentify_source(target, target["content"], new_name, copying=True).encode("utf-8")
        mode = stat.S_IMODE((root / target["path"]).stat().st_mode)
        change = FileChange(destination.relative_to(root).as_posix(), None, replacement, mode)
        return _commit(root, snapshot, pool, [change], new_name, replacement)


def rename_pou(
    project_path: str, pou_name: str, new_name: str, expected_content_hash: str, expected_absent: bool,
    expected_reference_hashes: dict[str, str] | None = None,
) -> PouMutationResult:
    """Rename one POU and only proven reference sites, with exact affected-file revisions."""
    root = authorize_pou_project(project_path)
    load_project(str(root))
    with project_operation_lock(root):
        require_recovered(root)
        snapshot = _namespace_snapshot(root)
        target = _selected_pou(root, snapshot, pou_name, expected_content_hash)
        pool = library_pool()
        check_native_namespace(snapshot, pool, pou_name)
        destination = _new_destination(root, snapshot, pool, target, new_name, expected_absent)
        replacement = reidentify_source(target, target["content"], new_name, copying=False).encode("utf-8")
        references = reference_changes(root, snapshot, target, new_name)
        required = {path: _hash(snapshot[path]) for path in references}
        if (expected_reference_hashes or {}) != required:
            raise ToolError(
                "POU rename requires exact expected_reference_hashes for all affected files: "
                + json.dumps(required, sort_keys=True)
            )
        old_path = target["path"]
        mode = stat.S_IMODE((root / old_path).stat().st_mode)
        changes = [FileChange(destination.relative_to(root).as_posix(), None, replacement, mode)]
        for path, raw in sorted(references.items()):
            changes.append(FileChange(path, snapshot[path], raw, stat.S_IMODE((root / path).stat().st_mode)))
        changes.append(FileChange(old_path, snapshot[old_path], None, mode))
        return _commit(root, snapshot, pool, changes, new_name, replacement)


def delete_pou(project_path: str, pou_name: str, expected_content_hash: str) -> PouMutationResult:
    """Delete an unreferenced POU only after a target-specific static absence proof."""
    root = authorize_pou_project(project_path)
    load_project(str(root))
    with project_operation_lock(root):
        require_recovered(root)
        snapshot = _namespace_snapshot(root)
        target = _selected_pou(root, snapshot, pou_name, expected_content_hash)
        pool = library_pool()
        check_native_namespace(snapshot, pool, pou_name)
        reference_changes(root, snapshot, target, None)
        path = target["path"]
        mode = stat.S_IMODE((root / path).stat().st_mode)
        return _commit(root, snapshot, pool, [FileChange(path, snapshot[path], None, mode)], pou_name, None)
