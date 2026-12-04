"""Project lifecycle: create, metadata update, clone, export, and import.

Creation delegates to the official ``openplc-cli create`` path. Clone, export,
and import move only recognized current-format engineering files; they are a
bounded MCP package/copy operation, not an official OpenPLC archive format and
not a legacy converter.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.compiler import (
    _resolve_cli,
    invalidate_diagnostics,
    project_operation_lock,
)
from openplc_engineering_mcp.openplc.project import (
    ProjectType,
    is_contained,
    is_recognized_project_file,
    load_project_document,
    load_project_snapshot,
    metadata_content_hash,
    read_library_metadata,
    recognized_project_files,
)
from openplc_engineering_mcp.openplc.workspace import (
    require_project_under_roots,
    resolve_new_destination,
    resolve_new_file_destination,
    validate_project_name,
)

_PACKAGE_FORMAT = "openplc-engineering-mcp/project-package"
_PACKAGE_VERSION = 1
_PACKAGE_MANIFEST = ".openplc-mcp-package.json"
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_MAX_PACKAGE_ENTRIES = 20_000
_MAX_PACKAGE_ENTRY_BYTES = 32 * 1024 * 1024
_MAX_PACKAGE_TOTAL_BYTES = 100 * 1024 * 1024

_CREATE_LANGUAGES = ("il", "st", "ld", "sfc", "fbd")
_TIME_INTERVAL_RE = re.compile(r"(?:T|TIME)#(?:[0-9]+(?:[._][0-9]+)*(?:ms|us|ns|d|h|m|s)_?)+", re.I)
_PROJECT_KINDS = ("plc-project", "plc-library")
_LIBRARY_MANIFEST_FIELDS = ("name", "displayName", "version", "namespace", "description")


class CreateProjectResult(TypedDict):
    name: str
    type: ProjectType
    path: str


class UpdateProjectMetadataResult(TypedDict):
    name: str
    type: ProjectType
    path: str
    content_hash: str
    library: dict[str, str] | None


class CloneProjectResult(TypedDict):
    name: str
    type: ProjectType
    path: str
    files: list[str]


class ExportProjectResult(TypedDict):
    project_path: str
    archive_path: str
    files: list[str]


class ImportProjectResult(TypedDict):
    name: str
    type: ProjectType
    path: str
    files: list[str]


def _read_bytes(path: Path, *, label: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ToolError(f"Could not read {label}: {exc}") from exc


@contextlib.contextmanager
def _staged_bytes(path: Path, payload: bytes) -> Iterator[Path]:
    original_mode = stat.S_IMODE(path.stat().st_mode)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.chmod(temp_path, original_mode)
            os.fsync(handle.fileno())
        yield temp_path
    finally:
        with contextlib.suppress(OSError):
            temp_path.unlink()


@contextlib.contextmanager
def _owned_destination(destination: Path) -> Iterator[None]:
    """Claim a new directory exclusively; never clean up a preexisting directory."""
    try:
        destination.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise ToolError(f'Could not create destination "{destination}": {exc}') from exc
    identity = destination.stat()
    try:
        yield
    except BaseException:
        # A concurrent operation cannot claim an existing directory. Do not remove
        # a directory replaced by an external actor after our exclusive claim.
        try:
            if not destination.is_symlink() and os.path.samestat(identity, destination.stat()):
                shutil.rmtree(destination)
        except OSError as exc:
            raise ToolError(f'Could not clean up owned destination "{destination}": {exc}') from exc
        raise


def _check_metadata_targets(root: Path, project_type: ProjectType) -> None:
    files = [root / "project.json"]
    if project_type == "plc-library":
        files.append(root / "library.json")
    for path in files:
        if path.is_symlink() or not is_contained(root, path):
            raise ToolError(f"Metadata target must not be a symlink or escape the project: {path.name}")


def _commit_metadata(
    root: Path,
    project_type: ProjectType,
    expected_hash: str,
    changes: list[tuple[Path, bytes, bytes]],
) -> None:
    """Stage both old and new bytes before publishing; restore on partial failure."""
    try:
        with contextlib.ExitStack() as stack:
            staged = [
                (path, stack.enter_context(_staged_bytes(path, old)),
                 stack.enter_context(_staged_bytes(path, new)))
                for path, old, new in changes
            ]
            _check_metadata_targets(root, project_type)
            current_raw = _read_bytes(root / "project.json", label="project.json")
            library_raw = read_library_metadata(root, project_type)
            if metadata_content_hash(current_raw, library_raw) != expected_hash:
                raise ToolError("Project metadata changed while staging: call validate_project() again")
            applied: list[tuple[Path, Path]] = []
            try:
                for path, old_temp, new_temp in staged:
                    os.replace(new_temp, path)
                    applied.append((path, old_temp))
            except OSError as exc:
                try:
                    for path, old_temp in reversed(applied):
                        os.replace(old_temp, path)
                except OSError as rollback_error:
                    invalidate_diagnostics(str(root))
                    raise ToolError(
                        f"Metadata update failed and rollback failed; inspect project: {rollback_error}"
                    ) from exc
                raise
    except OSError as exc:
        raise ToolError(f"Could not update project metadata: {exc}") from exc


def _run_create_cli(
    name: str,
    parent: Path,
    project_type: ProjectType,
    language: str,
    interval: str,
    destination: Path,
) -> None:
    executable = _resolve_cli()
    command = [
        executable,
        "create",
        name,
        "--path",
        str(parent),
        "--type",
        project_type,
        "--language",
        language,
        f"--time={interval}",
        "--json",
        # The destination was exclusively created by this operation.
        "--force",
    ]
    try:
        if os.name == "nt":
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
            )
        else:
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

    try:
        stdout, stderr = process.communicate(timeout=120)
    except subprocess.TimeoutExpired as exc:
        _kill(process)
        raise ToolError("openplc-cli create timed out after 120 seconds") from exc

    if process.returncode != 0:
        detail = (stderr or stdout or "").strip()
        raise ToolError(
            f"openplc-cli create failed with exit code {process.returncode}"
            + (f": {detail[-800:]}" if detail else "")
        )
    if not destination.is_dir() or not (destination / "project.json").is_file():
        detail = (stderr or stdout or "").strip()
        raise ToolError(
            "openplc-cli create did not produce a recognizable project"
            + (f": {detail[-800:]}" if detail else "")
        )


def _kill(process: subprocess.Popen) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=10,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        process.wait(timeout=5)


def create_project(
    name: str,
    path: str,
    project_type: ProjectType = "plc-project",
    language: str = "st",
    time_interval: str = "T#20ms",
) -> CreateProjectResult:
    """Create a new PLC project or library through the official OpenPLC CLI.

    ``path`` is the existing parent directory under an authorized workspace
    root; the project directory is ``path/name``. The destination must not
    already exist. Compilation is not triggered.
    """
    if project_type not in _PROJECT_KINDS:
        raise ToolError(f"project_type must be one of {', '.join(_PROJECT_KINDS)}")
    if language not in _CREATE_LANGUAGES:
        raise ToolError(f"language must be one of {', '.join(_CREATE_LANGUAGES)}")
    interval = time_interval.strip()
    if not _TIME_INTERVAL_RE.fullmatch(interval):
        raise ToolError("time_interval must be an IEC duration such as T#20ms")

    safe_name = validate_project_name(name)
    destination = resolve_new_destination(path, safe_name, label="create destination")
    parent = destination.parent

    with _owned_destination(destination):
        _run_create_cli(safe_name, parent, project_type, language, interval, destination)
        root, created_name, created_type, _ = load_project_document(str(destination))
        if created_name != safe_name or created_type != project_type:
            raise ToolError("openplc-cli create returned unexpected project identity")
        if project_type == "plc-library" and not (root / "library.json").is_file():
            raise ToolError("openplc-cli create did not produce library.json")
    return {
        "name": created_name,
        "type": created_type,
        "path": str(root),
    }


def _apply_meta_name(document: dict[str, Any], name: str) -> None:
    meta = document.get("meta")
    if not isinstance(meta, dict):
        raise ToolError("project.json meta must be an object")
    meta["name"] = name


def update_project_metadata(
    project_path: str,
    expected_content_hash: str,
    *,
    name: str | None = None,
    version: str | None = None,
    description: str | None = None,
) -> UpdateProjectMetadataResult:
    """Update verified editable project metadata under optimistic concurrency.

    ``expected_content_hash`` must match the metadata revision from validate_project.
    ``name`` updates ``meta.name``. ``version`` and ``description`` update
    ``library.json`` and are rejected for projects
    without a library manifest. Unknown metadata and non-target files are
    preserved. The project type is immutable.
    """
    if not _CONTENT_HASH_RE.match(expected_content_hash):
        raise ToolError("Invalid expected content hash")
    if name is None and version is None and description is None:
        raise ToolError("At least one of name, version, or description must be provided")

    safe_name = validate_project_name(name) if name is not None else None
    if version is not None and not version.strip():
        raise ToolError("version must not be empty")
    if description is not None and not description.strip():
        raise ToolError("description must not be empty")

    if not project_path.strip():
        raise ToolError("project_path must not be empty")
    root = Path(project_path).expanduser().resolve()
    require_project_under_roots(root, label="metadata project")
    with project_operation_lock(root):
        if (root / "project.json").is_symlink():
            raise ToolError("project.json metadata target must not be a symlink")
        root, project_name, project_type, document, project_raw = load_project_snapshot(str(root))
        _check_metadata_targets(root, project_type)
        library_raw = read_library_metadata(root, project_type)
        current_hash = metadata_content_hash(project_raw, library_raw)
        if current_hash != expected_content_hash:
            raise ToolError(
                "Project metadata changed since it was read: call validate_project() "
                "again for a fresh content_hash before updating metadata"
            )

        if (version is not None or description is not None) and project_type != "plc-library":
            raise ToolError("version and description are only supported for plc-library projects")

        next_name = safe_name if safe_name is not None else project_name
        project_payload = project_raw
        if next_name != project_name:
            _apply_meta_name(document, next_name)
            project_payload = (json.dumps(document, indent=2) + "\n").encode("utf-8")

        library_info: dict[str, str] | None = None
        library_payload = library_raw
        changes: list[tuple[Path, bytes, bytes]] = []
        if project_type == "plc-library":
            if library_raw is None:
                raise ToolError("library.json is missing; cannot update library metadata")
            library_payload, library_info = _stage_library_manifest(
                library_raw,
                name=safe_name,
                version=version.strip() if version is not None else None,
                description=description.strip() if description is not None else None,
            )
            if library_payload != library_raw:
                changes.append((root / "library.json", library_raw, library_payload))

        if project_payload != project_raw:
            changes.append((root / "project.json", project_raw, project_payload))
        _commit_metadata(root, project_type, expected_content_hash, changes)
        if changes:
            invalidate_diagnostics(str(root))
        new_hash = metadata_content_hash(project_payload, library_payload)
        return {
            "name": next_name,
            "type": project_type,
            "path": str(root),
            "content_hash": new_hash,
            "library": library_info,
        }


def _stage_library_manifest(
    raw: bytes,
    *,
    name: str | None,
    version: str | None,
    description: str | None,
) -> tuple[bytes, dict[str, str]]:
    try:
        text = raw.decode("utf-8")
        manifest = json.loads(text)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ToolError(f"library.json is not valid JSON: {exc}") from exc
    if not isinstance(manifest, dict):
        raise ToolError("library.json must contain a JSON object")

    if name is not None:
        manifest["name"] = name
        manifest["displayName"] = name
    if version is not None:
        manifest["version"] = version
    if description is not None:
        manifest["description"] = description

    payload = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    info = {
        key: str(manifest[key])
        for key in _LIBRARY_MANIFEST_FIELDS
        if key in manifest and manifest[key] is not None
    }
    if payload == raw:
        return raw, info
    return payload, info


def _recognized_relative_files(root: Path) -> list[Path]:
    files = recognized_project_files(root)
    if root / "project.json" not in files:
        raise ToolError("Source project has no contained project.json")
    return files


def _relative_posix(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def clone_project(
    project_path: str,
    path: str,
    *,
    name: str | None = None,
) -> CloneProjectResult:
    """Copy recognized current-format engineering content to a new destination.

    ``path`` is the existing parent directory; the clone is ``path/<name>``.
    Build outputs, credentials, and unrecognized sidecar files are not copied.
    The destination must not exist. Reading uses normal project preconditions.
    """
    source_root, _, _, _ = load_project_document(project_path)
    with project_operation_lock(source_root):
        source_root, source_name, source_type, _ = load_project_document(str(source_root))
        safe_name = validate_project_name(name if name is not None else source_name)
        destination = resolve_new_destination(path, safe_name, label="clone destination")
        if destination.is_relative_to(source_root):
            raise ToolError("Clone destination must be outside the source project")
        sources = _recognized_relative_files(source_root)
        with _owned_destination(destination):
            try:
                for src in sources:
                    rel = _relative_posix(source_root, src)
                    dest = destination / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dest)

                _rename_copy(destination, source_type, source_name, safe_name)
                root, cloned_name, cloned_type, _ = load_project_document(str(destination))
                files = sorted(_relative_posix(root, item) for item in _recognized_relative_files(root))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise ToolError(f'Could not write clone destination "{destination}": {exc}') from exc

    return {
        "name": cloned_name,
        "type": cloned_type,
        "path": str(root),
        "files": files,
    }


def _rename_copy(destination: Path, project_type: ProjectType, old_name: str, name: str) -> None:
    if name == old_name:
        return
    _, _, _, document = load_project_document(str(destination))
    _apply_meta_name(document, name)
    (destination / "project.json").write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    if project_type == "plc-library":
        library_file = destination / "library.json"
        if not library_file.is_file():
            raise ToolError("library.json is missing")
        payload, _ = _stage_library_manifest(
            _read_bytes(library_file, label="library.json"), name=name, version=None, description=None
        )
        library_file.write_bytes(payload)


def _assert_safe_package_entry(name: str) -> str:
    # Package names are canonical POSIX paths, not platform-dependent aliases.
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        raise ToolError(f"Package contains an absolute path: {name}")
    if "\0" in name:
        raise ToolError("Package contains a path with a null byte")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts) or "\\" in name:
        raise ToolError(f"Package contains a noncanonical path or escapes the project: {name}")
    if any(
        part.endswith((" ", "."))
        or re.search(r'[<>:"|?*\x00-\x1f]', part)
        or re.fullmatch(r"(?i:con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".")[0])
        for part in parts
    ):
        raise ToolError(f"Package contains a nonportable path: {name}")
    if name != _PACKAGE_MANIFEST and not is_recognized_project_file(name):
        raise ToolError(f"Package contains an unrecognized project file: {name}")
    return name


def _check_package_paths(names: list[str]) -> None:
    if len(names) > _MAX_PACKAGE_ENTRIES:
        raise ToolError(f"Package has too many files ({len(names)})")
    seen: set[str] = set()
    for name in names:
        key = _assert_safe_package_entry(name).casefold()
        if key in seen:
            raise ToolError(f"Package contains duplicate or colliding path: {name}")
        seen.add(key)
    for key in seen:
        parts = key.split("/")
        if any("/".join(parts[:i]) in seen for i in range(1, len(parts))):
            raise ToolError(f"Package contains a file/directory collision: {key}")


def export_project(project_path: str, archive_path: str) -> ExportProjectResult:
    """Export recognized current-format engineering files to a ZIP package.

    The package is an MCP current-format project package (ZIP of relative
    paths plus a small manifest), not an official OpenPLC archive. ``build/``
    outputs and unrecognized sidecar files are excluded. The archive
    destination must not exist and must be under an authorized workspace root.
    """
    root, _, _, _ = load_project_document(project_path)
    destination = resolve_new_file_destination(archive_path, label="export archive")
    entries: list[tuple[str, bytes]] = []
    total = 0
    with project_operation_lock(root):
        sources = _recognized_relative_files(root)
        names = [_relative_posix(root, src) for src in sources]
        _check_package_paths([_PACKAGE_MANIFEST, *names])
        for src, rel in zip(sources, names, strict=True):
            try:
                with src.open("rb") as handle:
                    raw = handle.read(_MAX_PACKAGE_ENTRY_BYTES + 1)
            except OSError as exc:
                raise ToolError(f"Could not read {rel}: {exc}") from exc
            if len(raw) > _MAX_PACKAGE_ENTRY_BYTES:
                raise ToolError(f"Project file exceeds package entry limit: {rel}")
            total += len(raw)
            if total > _MAX_PACKAGE_TOTAL_BYTES:
                raise ToolError("Project exceeds package total size limit")
            entries.append((rel, raw))

    manifest = {
        "format": _PACKAGE_FORMAT,
        "version": _PACKAGE_VERSION,
        "files": names,
    }
    manifest_raw = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    if len(manifest_raw) > _MAX_PACKAGE_ENTRY_BYTES or total + len(manifest_raw) > _MAX_PACKAGE_TOTAL_BYTES:
        raise ToolError("Project package manifest exceeds package size limits")

    temp_path: Path | None = None
    try:
        fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", dir=destination.parent)
        temp_path = Path(temp_name)
        with os.fdopen(fd, "wb") as handle:
            with zipfile.ZipFile(handle, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                bundle.writestr(_PACKAGE_MANIFEST, manifest_raw)
                for rel, raw in entries:
                    bundle.writestr(rel, raw)
            handle.flush()
            os.fsync(handle.fileno())
        # Linking is atomic and refuses an existing name (unlike os.replace).
        os.link(temp_path, destination)
    except OSError as exc:
        raise ToolError(f'Could not write export archive "{destination}": {exc}') from exc
    finally:
        if temp_path is not None:
            with contextlib.suppress(OSError):
                temp_path.unlink()

    return {
        "project_path": str(root),
        "archive_path": str(destination),
        "files": [rel for rel, _ in entries],
    }


def import_project(archive_path: str, path: str, *, name: str | None = None) -> ImportProjectResult:
    """Import an MCP current-format project package into a new destination.

    Only recognized relative paths from the package are extracted. Absolute
    paths, traversal, oversized entries, and missing ``project.json`` are
    rejected. The destination directory must not exist and must be under an
    authorized workspace root. This is not a PLCopen or legacy converter.
    """
    if not archive_path or not archive_path.strip():
        raise ToolError("archive_path must not be empty")
    archive = Path(archive_path).expanduser()
    try:
        archive_resolved = archive.resolve()
    except OSError as exc:
        raise ToolError(f'Could not resolve archive_path "{archive_path}": {exc}') from exc
    if not archive_resolved.is_file():
        raise ToolError(f'archive_path is not a file: "{archive_resolved}"')

    try:
        with zipfile.ZipFile(archive_resolved, "r") as bundle:
            infos = bundle.infolist()
            names = [info.orig_filename for info in infos]
            _check_package_paths(names)
            if _PACKAGE_MANIFEST not in names:
                raise ToolError("Package has no project package manifest")
            total = 0
            for info in infos:
                mode = stat.S_IFMT(info.external_attr >> 16)
                if info.is_dir() or mode not in (0, stat.S_IFREG):
                    raise ToolError(f"Package entry is not a regular file: {info.filename}")
                if info.file_size > _MAX_PACKAGE_ENTRY_BYTES:
                    raise ToolError(f"Package entry is too large: {info.filename}")
                total += info.file_size
                if total > _MAX_PACKAGE_TOTAL_BYTES:
                    raise ToolError("Package expanded beyond the size limit")

            manifest = json.loads(bundle.read(_PACKAGE_MANIFEST).decode("utf-8"))
            if not isinstance(manifest, dict):
                raise ToolError("Package manifest must be a JSON object")
            if manifest.get("format") != _PACKAGE_FORMAT:
                raise ToolError("Package format is not supported")
            if type(manifest.get("version")) is not int or manifest["version"] != _PACKAGE_VERSION:
                raise ToolError(f"Unsupported package version: {manifest.get('version')!r}")
            files = [item for item in names if item != _PACKAGE_MANIFEST]
            manifest_files = manifest.get("files")
            if not isinstance(manifest_files, list) or not all(
                isinstance(item, str) for item in manifest_files
            ):
                raise ToolError("Package manifest files must be a list of strings")
            if sorted(manifest_files) != sorted(files):
                raise ToolError("Package manifest file list does not match archive contents")
            if "project.json" not in files:
                raise ToolError("Package has no project.json")
            planned = [(item, bundle.read(item)) for item in files]
            if any(len(raw) > _MAX_PACKAGE_ENTRY_BYTES for _, raw in planned):
                raise ToolError("Package entry exceeds size limit")
            project_doc = json.loads(next(raw for rel, raw in planned if rel == "project.json"))
    except (zipfile.BadZipFile, OSError, UnicodeError, json.JSONDecodeError, RuntimeError,
            NotImplementedError) as exc:
        raise ToolError(f"Invalid project package: {exc}") from exc

    if not isinstance(project_doc, dict):
        raise ToolError("Package project.json is not a JSON object")
    meta = project_doc.get("meta")
    if not isinstance(meta, dict) or not isinstance(meta.get("name"), str):
        raise ToolError("Package project.json is missing a valid meta.name")
    package_name = meta["name"]
    kind = meta.get("type")
    if kind not in _PROJECT_KINDS:
        raise ToolError("Package project.json has unsupported meta.type")
    if kind == "plc-library" and "library.json" not in files:
        raise ToolError("Library package has no library.json")
    safe_name = validate_project_name(name if name is not None else package_name)
    destination = resolve_new_destination(path, safe_name, label="import destination")

    with _owned_destination(destination):
        try:
            for rel, raw in planned:
                dest = destination / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw)

            _, _, project_type, _ = load_project_document(str(destination))
            _rename_copy(destination, project_type, package_name, safe_name)
            root, imported_name, imported_type, _ = load_project_document(str(destination))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ToolError(f'Could not import project into "{destination}": {exc}') from exc

    return {
        "name": imported_name,
        "type": imported_type,
        "path": str(root),
        "files": sorted(rel for rel, _ in planned),
    }
