"""OpenPLC project loading, validation, and structure inspection."""

import hashlib
import json
import os
from pathlib import Path
from typing import Literal, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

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
_POU_SOURCE_SUFFIXES = {".st", ".il", ".ld", ".fbd", ".py", ".cpp"}
_SOURCE_SUFFIXES = _POU_SOURCE_SUFFIXES | {".json"}


def load_project_document(
    project_path: str,
) -> tuple[Path, str, ProjectType, dict[str, object]]:
    """Load an OpenPLC project while retaining its parsed project.json document.

    Returns:
        The resolved project root, project name, project type, and the parsed project.json
        document for domain inspections that need it.

    Raises:
        ToolError: If the project path or project.json is invalid.
    """
    if not project_path.strip():
        raise ToolError("project_path must not be empty")

    root = Path(project_path).expanduser().resolve()
    if not root.exists():
        raise ToolError(f'Project path does not exist: "{root}"')
    if not root.is_dir():
        raise ToolError(f'Project path is not a directory: "{root}"')

    project_file = root / "project.json"
    if not project_file.is_file():
        raise ToolError(f'OpenPLC project not recognized: "{root}" does not contain project.json')

    try:
        content = project_file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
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

    return root, name, cast(ProjectType, project_type), cast(dict[str, object], project)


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


def validate_project(project_path: str) -> ProjectValidation:
    """Check the MCP's shallow OpenPLC project preconditions.

    Returns the shallow validation result plus ``content_hash``, the exact-byte
    SHA-256 token of ``project.json`` required for metadata updates.

    Raises:
        ToolError: If the project path or required metadata is invalid.
    """
    root, name, project_type = load_project(project_path)
    try:
        raw = (root / "project.json").read_bytes()
    except OSError as exc:
        raise ToolError(f"Could not read project.json: {exc}") from exc
    content_hash = "sha256:" + hashlib.sha256(raw).hexdigest()
    return {
        "valid": True,
        "name": name,
        "type": project_type,
        "warnings": [],
        "content_hash": content_hash,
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
    if not directory.is_dir():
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


def _recognized_files(root: Path, relative_dir: str, suffixes: set[str]) -> list[str]:
    return [
        path.relative_to(root).as_posix() for path in list_source_files(root, relative_dir, suffixes)
    ]


def get_project_structure(project_path: str) -> ProjectStructure:
    """Inspect the relevant on-disk structure of an OpenPLC Editor project."""
    root, name, project_type = load_project(project_path)

    files = ["project.json"]
    for relative_path in ("library.json", "devices/configuration.json", "devices/pin-mapping.json"):
        if (root / relative_path).is_file():
            files.append(relative_path)

    for relative_dir in ("pous/functions", "pous/function-blocks", "pous/programs"):
        files.extend(_recognized_files(root, relative_dir, _POU_SOURCE_SUFFIXES))

    files.extend(_recognized_files(root, "devices/servers", _SOURCE_SUFFIXES))
    files.extend(_recognized_files(root, "devices/remote", _SOURCE_SUFFIXES))
    files.extend(_recognized_files(root, "datatypes", {".dt"}))

    return {
        "path": str(root),
        "name": name,
        "type": project_type,
        "files": sorted(set(files)),
    }
