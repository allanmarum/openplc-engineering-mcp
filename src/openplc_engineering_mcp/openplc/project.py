"""OpenPLC project loading, validation, and structure inspection."""

import hashlib
import json
import os
from pathlib import Path
from typing import Literal, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.recovery import RECOVERY_RECORD, recovery_required

ProjectType = Literal["plc-project", "plc-library"]


class ProjectStructure(TypedDict):
    path: str
    name: str
    type: ProjectType
    files: list[str]


class ProjectValidation(TypedDict):
    valid: bool
    name: str | None
    type: ProjectType | None
    warnings: list[str]
    content_hash: str | None


_PROJECT_TYPES = {"plc-project", "plc-library"}
# Physical inventory policy (not a source parser). Keep all readers aligned.
POU_DIRECTORIES: tuple[tuple[Literal["function", "function-block", "program"], str], ...] = (
    ("function", "pous/functions"),
    ("function-block", "pous/function-blocks"),
    ("program", "pous/programs"),
)
POU_LANGUAGES = {
    ".st": "st", ".il": "il", ".ld": "ld", ".fbd": "fbd", ".py": "python", ".cpp": "cpp",
}
_POU_SOURCE_SUFFIXES = set(POU_LANGUAGES)
_SOURCE_SUFFIXES = _POU_SOURCE_SUFFIXES | {".json"}


def load_project_document(
    project_path: str,
) -> tuple[Path, str, ProjectType, dict[str, object]]:
    """Load an OpenPLC project while retaining its parsed project.json document."""
    root, name, project_type, document, _ = load_project_snapshot(project_path)
    return root, name, project_type, document


def load_project_snapshot(
    project_path: str,
) -> tuple[Path, str, ProjectType, dict[str, object], bytes]:
    """Parse and return the exact bytes from one read of project.json.

    Returns:
        The resolved project root, project name, project type, and the parsed project.json
        document for domain inspections that need it.

    Raises:
        ToolError: If the project path or project.json is invalid.
    """
    root = resolve_project_root(project_path)
    project_file = root / "project.json"
    if not project_file.is_file() or not is_contained(root, project_file):
        raise ToolError(f'OpenPLC project not recognized: "{root}" does not contain project.json')

    try:
        raw = project_file.read_bytes()
    except OSError as exc:
        raise ToolError(f"Could not read project.json: {exc}") from exc
    name, project_type, document = parse_project_metadata(raw)
    return root, name, project_type, document, raw


def resolve_project_root(project_path: str) -> Path:
    """Resolve and validate the directory without reading engineering files."""
    if not project_path.strip():
        raise ToolError("project_path must not be empty")

    root = Path(project_path).expanduser().resolve()
    if not root.exists():
        raise ToolError(f'Project path does not exist: "{root}"')
    if not root.is_dir():
        raise ToolError(f'Project path is not a directory: "{root}"')
    return root


def parse_project_metadata(raw: bytes) -> tuple[str, ProjectType, dict[str, object]]:
    """Validate metadata from already captured bytes, without reopening the file."""
    try:
        content = raw.decode("utf-8")
    except UnicodeError as exc:
        raise ToolError(f"Could not read project.json: {exc}") from exc

    try:
        project = json.loads(content)
    except json.JSONDecodeError as exc:
        raise ToolError(f"project.json is not valid JSON: {exc.msg}") from exc

    if not isinstance(project, dict):
        raise ToolError("OpenPLC project not recognized: project.json must contain a JSON object")

    meta = project.get("meta")
    if not isinstance(meta, dict):
        raise ToolError("OpenPLC project not recognized: project.json is missing meta")

    name = meta.get("name")
    project_type = meta.get("type")
    if not isinstance(name, str):
        raise ToolError("OpenPLC project not recognized: project.json meta.name must be a string")
    if not isinstance(project_type, str) or project_type not in _PROJECT_TYPES:
        raise ToolError("OpenPLC project not recognized: unsupported project.json meta.type")

    return name, cast(ProjectType, project_type), cast(dict[str, object], project)


def load_project(project_path: str) -> tuple[Path, str, ProjectType]:
    """Load the basic metadata required from an OpenPLC Editor project.

    Returns:
        The resolved project root, project name, and project type.

    Raises:
        ToolError: If the project path or project.json is invalid.
    """
    root, name, project_type, _ = load_project_document(project_path)
    return root, name, project_type


def get_configuration_resource(project: dict[str, object]) -> dict[str, object] | None:
    """Return the current OpenPLC configuration resource from a project document.

    Returns:
        The ``data.configuration.resource`` object, or ``None`` when it is absent.

    Raises:
        ToolError: If the configuration resource path has an invalid type or uses the
            unsupported historical ``data.configurations`` representation.
    """
    data = project.get("data")
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ToolError("project.json data must be an object")

    configuration = data.get("configuration")
    if configuration is None:
        if "configurations" in data:
            raise ToolError("Unsupported OpenPLC project format: expected data.configuration")
        return None
    if not isinstance(configuration, dict):
        raise ToolError("project.json data.configuration must be an object")

    resource = configuration.get("resource")
    if resource is None:
        return None
    if not isinstance(resource, dict):
        raise ToolError("project.json data.configuration.resource must be an object")
    return cast(dict[str, object], resource)


def read_library_metadata(root: Path, project_type: ProjectType) -> bytes | None:
    """Read the optional library manifest participating in the metadata revision."""
    if project_type != "plc-library":
        return None
    path = root / "library.json"
    if not path.exists() and not path.is_symlink():
        return None
    if not path.is_file() or not is_contained(root, path):
        raise ToolError("library.json must be a regular file inside the project")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ToolError(f"Could not read library.json: {exc}") from exc


def metadata_content_hash(project_raw: bytes, library_raw: bytes | None) -> str:
    """Hash project bytes; for libraries also bind the manifest with length framing."""
    digest = hashlib.sha256()
    if library_raw is not None:
        digest.update(b"openplc-mcp-library-metadata-v1\0")
        digest.update(len(project_raw).to_bytes(8, "big"))
    digest.update(project_raw)
    if library_raw is not None:
        digest.update(library_raw)
    return "sha256:" + digest.hexdigest()


def validate_project(project_path: str, native_model: bool = False) -> ProjectValidation:
    """Check shallow preconditions or explicitly validate the native project model."""
    if native_model:
        from openplc_engineering_mcp.openplc.native_project import inspect_native_project

        result = inspect_native_project(project_path)
        warnings = result["warnings"]
        if recovery_required(Path(result["root"])):
            warnings.append(f"Project recovery required: inspect {RECOVERY_RECORD}")
        return {
            "valid": not warnings, "name": result["name"], "type": result["type"],
            "warnings": warnings, "content_hash": result["content_hash"],
        }
    root, name, project_type, _, raw = load_project_snapshot(project_path)
    return {
        "valid": True,
        "name": name,
        "type": project_type,
        "warnings": (
            [f"Project recovery required: inspect {RECOVERY_RECORD} before further unsafe operations"]
            if recovery_required(root) else []
        ),
        "content_hash": metadata_content_hash(raw, read_library_metadata(root, project_type)),
    }


def is_contained(root: Path, path: Path) -> bool:
    """Check whether a path's resolved target stays inside the project root."""
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def _inspection_error(error: OSError) -> None:
    """Convert an unreadable directory during enumeration into a named tool error."""
    raise ToolError(f'Could not inspect directory "{error.filename}": {error}') from error


def list_source_files(root: Path, relative_dir: str, suffixes: set[str]) -> list[Path]:
    """Return recognized source files stored inside a project-relative directory, sorted.

    Directory symlinks are not followed and file symlinks whose resolved target
    escapes the project root are excluded. Unreadable directories and files raise
    a tool error instead of being silently skipped as if absent.
    """
    directory = root / relative_dir
    if directory.is_symlink() or not is_contained(root, directory) or not directory.is_dir():
        return []

    found: list[Path] = []
    for current, _dirs, file_names in os.walk(directory, onerror=_inspection_error):
        for file_name in file_names:
            path = Path(current) / file_name
            if path.suffix.lower() not in suffixes:
                continue
            try:
                recognized = path.is_file()
            except OSError as exc:
                raise ToolError(f'Could not inspect file "{path}": {exc}') from exc
            if recognized and is_contained(root, path):
                found.append(path)

    return sorted(found)


_FIXED_PROJECT_FILES = (
    "project.json", "library.json", "devices/configuration.json", "devices/pin-mapping.json",
)
_PROJECT_FILE_GROUPS = (
    *((directory, _POU_SOURCE_SUFFIXES) for _, directory in POU_DIRECTORIES),
    ("devices/servers", _SOURCE_SUFFIXES),
    ("devices/remote", _SOURCE_SUFFIXES),
    ("datatypes", {".dt"}),
)


def is_recognized_project_file(relative: str) -> bool:
    """Match the same canonical project-relative layout used by inventory and packages."""
    if relative in _FIXED_PROJECT_FILES:
        return True
    return any(
        relative.startswith(directory + "/") and Path(relative).suffix.lower() in suffixes
        for directory, suffixes in _PROJECT_FILE_GROUPS
    )


def recognized_project_files(root: Path) -> list[Path]:
    """Enumerate recognized files without allowing resolved paths outside the project."""
    files = [
        root / relative
        for relative in _FIXED_PROJECT_FILES
        if (root / relative).is_file() and is_contained(root, root / relative)
    ]
    for directory, suffixes in _PROJECT_FILE_GROUPS:
        files.extend(list_source_files(root, directory, suffixes))
    return sorted(set(files))


def get_project_structure(project_path: str) -> ProjectStructure:
    """Inspect the relevant on-disk structure of an OpenPLC Editor project."""
    root, name, project_type = load_project(project_path)

    files = [path.relative_to(root).as_posix() for path in recognized_project_files(root)]

    return {
        "path": str(root),
        "name": name,
        "type": project_type,
        "files": sorted(set(files)),
    }
