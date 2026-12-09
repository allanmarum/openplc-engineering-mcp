"""Scoped native configuration reads; no project path is passed to the Node process."""

import json
from pathlib import Path
from typing import Any, Literal

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.project import (
    get_configuration_resource,
    is_contained,
    list_source_files,
    load_project_document,
)

Scope = Literal["execution", "globals", "gvls", "io", "communication"]
_LIMIT = 3 * 1024 * 1024


def _invoke(scope: Scope, source: object) -> Any:
    try:
        payload = json.dumps(source, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ToolError("Invalid persisted configuration JSON") from exc
    result = invoke_native("configuration_projection", payload, scope=scope)
    if scope in {"execution", "io"}:
        fields = ("tasks", "program_instances") if scope == "execution" else ("io_points",)
        if not isinstance(result, dict) or any(not isinstance(result.get(key), list) for key in fields):
            raise ToolError("Invalid native configuration projection")
        if scope == "io" and not isinstance(result.get("device_board"), str):
            raise ToolError("Invalid native device board projection")
    elif not isinstance(result, list):
        raise ToolError("Invalid native configuration projection")
    return result


def inspect_resource(project_path: str, scope: Literal["execution", "globals"]) -> Any:
    """Inspect only the requested resource collection(s), including sparse projects."""
    _, _, _, project = load_project_document(project_path)
    resource = get_configuration_resource(project) or {}
    fields = ("tasks", "instances") if scope == "execution" else ("globalVariables",)
    return _invoke(scope, {key: resource[key] for key in fields if key in resource})


def inspect_gvls(project: dict[str, object]) -> list[dict[str, Any]]:
    data = project.get("data")
    lists = data.get("globalVariableLists") if isinstance(data, dict) else None
    if lists is None:
        return []
    return _invoke("gvls", lists)


def _read_json(root: Path, path: Path, remaining: int) -> tuple[object, int]:
    label = path.relative_to(root).as_posix()
    if not is_contained(root, path):
        raise ToolError(f"Configuration file is outside the project: {label}")
    try:
        with path.open("rb") as handle:
            raw = handle.read(remaining + 1)
        if len(raw) > remaining:
            raise ToolError("Native configuration snapshot exceeds the size limit")
        content = raw.decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise ToolError(f"Could not read {label}: {exc}") from exc
    try:
        return json.loads(content), remaining - len(raw)
    except json.JSONDecodeError as exc:
        raise ToolError(f"{label} is not valid JSON: {exc.msg}") from exc


def _optional_json(root: Path, relative: str, remaining: int) -> tuple[object, int]:
    path = root / relative
    if path.is_symlink() and not is_contained(root, path):
        raise ToolError(f"Configuration file is outside the project: {relative}")
    if not path.exists():
        return {}, remaining
    if not path.is_file():
        raise ToolError(f"Configuration path is not a regular file: {relative}")
    return _read_json(root, path, remaining)


def inspect_io(project_path: str) -> dict[str, Any]:
    root, _, project_type, _ = load_project_document(project_path)
    if project_type != "plc-project":
        raise ToolError("I/O configuration is only available for OpenPLC plc-project projects")
    configuration, remaining = _optional_json(root, "devices/configuration.json", _LIMIT)
    mapping, _ = _optional_json(root, "devices/pin-mapping.json", remaining)
    return _invoke("io", {"configuration": configuration, "mapping": mapping})


def inspect_communication(root: Path, project: dict[str, object]) -> list[dict[str, Any]]:
    """Read canonical server/remote JSON files; expose only navigation fields."""
    data = project.get("data")
    remaining = _LIMIT

    def read_group(directory: str) -> list[dict[str, object]]:
        nonlocal remaining
        files: list[dict[str, object]] = []
        for path in list_source_files(root, directory, {".json"}):
            content, remaining = _read_json(root, path, remaining)
            files.append({"path": path.relative_to(root).as_posix(), "content": content})
        return files

    source = {
        "servers": read_group("devices/servers"),
        "remotes": read_group("devices/remote"),
        "embeddedServers": data.get("servers") if isinstance(data, dict) else None,
        "embeddedRemotes": data.get("remoteDevices") if isinstance(data, dict) else None,
    }
    if not any(source.values()):
        return []
    return _invoke("communication", source)
