"""Project lifecycle: create, metadata update, clone, export, and import.

Creation delegates to the official ``openplc-cli create`` path. Clone, export,
and import move only recognized current-format engineering files; they are a
bounded MCP package/copy operation, not an official OpenPLC archive format and
not a legacy converter.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.compiler import _resolve_cli, project_operation_lock
from openplc_engineering_mcp.openplc.project import (
    _POU_SOURCE_SUFFIXES,
    ProjectType,
    list_source_files,
    load_project_document,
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


def _sha256_token(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def _read_bytes(path: Path, *, label: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ToolError(f"Could not read {label}: {exc}") from exc


def _write_bytes_atomic(path: Path, payload: bytes) -> None:
    directory = path.parent
    try:
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=directory)
    except OSError as exc:
        raise ToolError(f'Could not write "{path}": {exc}') from exc
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    except OSError as exc:
        with contextlib.suppress(OSError):
            temp_path.unlink()
        raise ToolError(f'Could not write "{path}": {exc}') from exc


def _project_json_hash(project_file: Path) -> str:
    return _sha256_token(_read_bytes(project_file, label="project.json"))


def _load_document_in_workspace(
    project_path: str, *, label: str
) -> tuple[Path, str, ProjectType, dict[str, Any]]:
    root, name, project_type, document = load_project_document(project_path)
    require_project_under_roots(root, label=label)
    return root, name, project_type, document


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
        "--time",
        interval,
        "--json",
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
    if not time_interval.strip():
        raise ToolError("time_interval must not be empty")

    safe_name = validate_project_name(name)
    destination = resolve_new_destination(path, safe_name, label="create destination")
    parent = destination.parent

    try:
        _run_create_cli(safe_name, parent, project_type, language, time_interval.strip(), destination)
    except ToolError:
        # Official CLI refuses existing destinations; if a partial tree remains
        # after a failed create that we know did not pre-exist, remove only that
        # destination directory so retries are clean.
        if destination.exists() and destination.is_dir():
            shutil.rmtree(destination, ignore_errors=True)
        raise

    root, created_name, created_type, _ = load_project_document(str(destination))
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

    ``expected_content_hash`` must match the exact ``project.json`` bytes from
    the latest read. ``name`` updates ``meta.name``. ``version`` and
    ``description`` update ``library.json`` and are rejected for projects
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

    root, project_name, project_type, document = _load_document_in_workspace(
        project_path, label="metadata project"
    )
    project_file = root / "project.json"
    with project_operation_lock(root):
        current_hash = _project_json_hash(project_file)
        if current_hash != expected_content_hash:
            raise ToolError(
                "project.json changed since it was read: call validate_project() "
                "again for a fresh content_hash before updating metadata"
            )

        if (
            version is not None or description is not None
        ) and project_type != "plc-library":
            raise ToolError("version and description are only supported for plc-library projects")

        next_name = safe_name if safe_name is not None else project_name
        _apply_meta_name(document, next_name)
        payload = (json.dumps(document, indent=2) + "\n").encode("utf-8")

        library_file = root / "library.json"
        library_info: dict[str, str] | None = None
        library_payload: bytes | None = None
        if project_type == "plc-library":
            staged = _stage_library_manifest(
                library_file,
                name=safe_name if safe_name is not None else None,
                version=version.strip() if version is not None else None,
                description=description.strip() if description is not None else None,
                project_name=project_name,
            )
            if staged is not None:
                library_payload, library_info = staged

        # Stage library first so a library failure leaves project.json untouched.
        if library_payload is not None and library_file.is_file():
            library_raw = _read_bytes(library_file, label="library.json")
            if library_payload != library_raw:
                _write_bytes_atomic(library_file, library_payload)

        _write_bytes_atomic(project_file, payload)
        new_hash = _project_json_hash(project_file)
        return {
            "name": next_name,
            "type": project_type,
            "path": str(root),
            "content_hash": new_hash,
            "library": library_info,
        }


def _stage_library_manifest(
    library_file: Path,
    *,
    name: str | None,
    version: str | None,
    description: str | None,
    project_name: str,
) -> tuple[bytes, dict[str, str]] | None:
    if not library_file.is_file():
        if version is not None or description is not None:
            raise ToolError("library.json is missing; cannot update version or description")
        if name is not None:
            raise ToolError("library.json is missing; cannot update library name")
        return None

    raw = _read_bytes(library_file, label="library.json")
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
    """Return recognized current-format engineering files under the project root."""
    files: list[Path] = []
    project_json = root / "project.json"
    if project_json.is_file():
        files.append(project_json)
    for relative in ("library.json", "devices/configuration.json", "devices/pin-mapping.json"):
        path = root / relative
        if path.is_file():
            files.append(path)

    for relative_dir in ("pous/functions", "pous/function-blocks", "pous/programs"):
        files.extend(list_source_files(root, relative_dir, set(_POU_SOURCE_SUFFIXES)))
    files.extend(list_source_files(root, "devices/servers", {".json"}))
    files.extend(list_source_files(root, "devices/remote", {".json"}))
    files.extend(list_source_files(root, "datatypes", {".dt"}))

    unique: dict[str, Path] = {}
    for path in files:
        if not path.is_file():
            continue
        if path.is_symlink():
            # Package only regular files; a symlink is not copied as itself.
            try:
                if not path.resolve().is_relative_to(root.resolve()):
                    continue
            except OSError:
                continue
            if path.resolve() == path:
                pass
            # Follow only if the target stays inside the root and is a regular file.
            target = path.resolve()
            if target.is_file() and target.is_relative_to(root.resolve()):
                unique[path.relative_to(root).as_posix()] = path
            continue
        unique[path.relative_to(root).as_posix()] = path
    return [unique[key] for key in sorted(unique)]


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
    The destination must not exist. The source project must be under an
    authorized root when it is mutated; reading uses normal project preconditions.
    """
    source_root, source_name, source_type, document = load_project_document(project_path)
    safe_name = validate_project_name(name) if name is not None else source_name
    destination = resolve_new_destination(path, safe_name, label="clone destination")

    sources = _recognized_relative_files(source_root)
    if not any(_relative_posix(source_root, src) == "project.json" for src in sources):
        raise ToolError("Source project has no project.json to clone")

    try:
        destination.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise ToolError(f'Could not create clone destination "{destination}": {exc}') from exc

    try:
        for src in sources:
            rel = _relative_posix(source_root, src)
            dest = destination / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dest)

        project_file = destination / "project.json"
        clone_doc = json.loads(project_file.read_text(encoding="utf-8"))
        if not isinstance(clone_doc, dict):
            raise ToolError("Cloned project.json is not a JSON object")
        meta = clone_doc.get("meta")
        if not isinstance(meta, dict):
            raise ToolError("Cloned project.json meta is missing")
        meta["name"] = safe_name
        project_file.write_text(json.dumps(clone_doc, indent=2) + "\n", encoding="utf-8")

        if source_type == "plc-library":
            library_file = destination / "library.json"
            if library_file.is_file():
                staged = _stage_library_manifest(
                    library_file,
                    name=safe_name,
                    version=None,
                    description=None,
                    project_name=source_name,
                )
                if staged is not None:
                    library_file.write_bytes(staged[0])
    except ToolError:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    except OSError as exc:
        shutil.rmtree(destination, ignore_errors=True)
        raise ToolError(f'Could not write clone destination "{destination}": {exc}') from exc

    root, cloned_name, cloned_type, _ = load_project_document(str(destination))
    return {
        "name": cloned_name,
        "type": cloned_type,
        "path": str(root),
        "files": sorted(_relative_posix(root, path) for path in _recognized_relative_files(root)),
    }


def _assert_safe_package_entry(name: str) -> str:
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ToolError(f"Package contains an absolute path: {name}")
    if "\0" in normalized:
        raise ToolError("Package contains a path with a null byte")
    parts = [part for part in normalized.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise ToolError(f"Package contains a path that escapes the project: {name}")
    if not parts:
        raise ToolError("Package contains an empty path")
    return "/".join(parts)


def export_project(project_path: str, archive_path: str) -> ExportProjectResult:
    """Export recognized current-format engineering files to a ZIP package.

    The package is an MCP current-format project package (ZIP of relative
    paths plus a small manifest), not an official OpenPLC archive. ``build/``
    outputs and unrecognized sidecar files are excluded. The archive
    destination must not exist and must be under an authorized workspace root.
    """
    root, _, _, _ = load_project_document(project_path)
    sources = _recognized_relative_files(root)
    destination = resolve_new_file_destination(archive_path, label="export archive")

    entries: list[tuple[str, bytes]] = []
    total = 0
    for src in sources:
        rel = _relative_posix(root, src)
        _assert_safe_package_entry(rel)
        raw = _read_bytes(src, label=rel)
        if len(raw) > _MAX_PACKAGE_ENTRY_BYTES:
            raise ToolError(f"Project file exceeds package entry limit: {rel}")
        total += len(raw)
        if total > _MAX_PACKAGE_TOTAL_BYTES:
            raise ToolError("Project exceeds package total size limit")
        entries.append((rel, raw))

    manifest = {
        "format": _PACKAGE_FORMAT,
        "version": _PACKAGE_VERSION,
        "files": [rel for rel, _ in entries],
    }
    manifest_raw = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")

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
        os.replace(temp_path, destination)
        temp_path = None
    except OSError as exc:
        if temp_path is not None:
            with contextlib.suppress(OSError):
                temp_path.unlink()
        raise ToolError(f'Could not write export archive "{destination}": {exc}') from exc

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
            infos = [info for info in bundle.infolist() if not info.is_dir()]
            if len(infos) > _MAX_PACKAGE_ENTRIES:
                raise ToolError(f"Package has too many files ({len(infos)})")
            if _PACKAGE_MANIFEST not in bundle.namelist():
                raise ToolError("Package has no project package manifest")
            try:
                manifest = json.loads(bundle.read(_PACKAGE_MANIFEST).decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise ToolError(f"Package manifest is not valid JSON: {exc}") from exc
            if not isinstance(manifest, dict):
                raise ToolError("Package manifest must be a JSON object")
            if manifest.get("format") != _PACKAGE_FORMAT:
                raise ToolError("Package format is not supported")
            if manifest.get("version") != _PACKAGE_VERSION:
                raise ToolError(f"Unsupported package version: {manifest.get('version')!r}")

            planned: list[tuple[str, bytes]] = []
            total = 0
            for info in infos:
                if info.filename.replace("\\", "/") == _PACKAGE_MANIFEST:
                    continue
                rel = _assert_safe_package_entry(info.filename)
                if info.file_size > _MAX_PACKAGE_ENTRY_BYTES:
                    raise ToolError(f"Package entry is too large: {rel}")
                raw = bundle.read(info)
                total += len(raw)
                if total > _MAX_PACKAGE_TOTAL_BYTES:
                    raise ToolError("Package expanded beyond the size limit")
                planned.append((rel, raw))

            if not any(rel == "project.json" for rel, _ in planned):
                raise ToolError("Package has no project.json")
            manifest_files = manifest.get("files")
            if not isinstance(manifest_files, list) or not all(
                isinstance(item, str) for item in manifest_files
            ):
                raise ToolError("Package manifest files must be a list of strings")
            if sorted(manifest_files) != sorted(rel for rel, _ in planned):
                raise ToolError("Package manifest file list does not match archive contents")
    except zipfile.BadZipFile as exc:
        raise ToolError(f"Package is not a readable ZIP archive: {exc}") from exc

    # Choose destination name from package project.json when name is omitted.
    project_doc = json.loads(next(raw for rel, raw in planned if rel == "project.json").decode("utf-8"))
    if not isinstance(project_doc, dict):
        raise ToolError("Package project.json is not a JSON object")
    meta = project_doc.get("meta")
    package_name = None
    if isinstance(meta, dict) and isinstance(meta.get("name"), str):
        package_name = meta["name"]
    if name is not None:
        safe_name = validate_project_name(name)
    else:
        safe_name = validate_project_name(package_name or "ImportedProject")

    destination = resolve_new_destination(path, safe_name, label="import destination")
    try:
        destination.mkdir(parents=False, exist_ok=False)
    except OSError as exc:
        raise ToolError(f'Could not create import destination "{destination}": {exc}') from exc

    try:
        for rel, raw in planned:
            dest = destination / rel
            # rel was validated; still refuse symlink parents created outside.
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)

        if safe_name != package_name and package_name is not None:
            project_file = destination / "project.json"
            doc = json.loads(project_file.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("meta"), dict):
                doc["meta"]["name"] = safe_name
                project_file.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
            library_file = destination / "library.json"
            if library_file.is_file():
                staged = _stage_library_manifest(
                    library_file,
                    name=safe_name,
                    version=None,
                    description=None,
                    project_name=package_name,
                )
                if staged is not None:
                    library_file.write_bytes(staged[0])

        root, imported_name, imported_type, _ = load_project_document(str(destination))
    except (ToolError, OSError, json.JSONDecodeError, UnicodeError):
        shutil.rmtree(destination, ignore_errors=True)
        raise

    return {
        "name": imported_name,
        "type": imported_type,
        "path": str(root),
        "files": sorted(rel for rel, _ in planned),
    }
