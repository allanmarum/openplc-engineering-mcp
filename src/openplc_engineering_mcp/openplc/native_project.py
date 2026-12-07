"""Strict, read-only snapshot integration with the pinned Editor parser and store."""

import json
import os
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.project import (
    is_contained,
    list_source_files,
    load_project_snapshot,
    metadata_content_hash,
    recognized_project_files,
)

_FOLDERS = {"programs": "program", "function-blocks": "function-block", "functions": "function"}
_LANGUAGES = {".st": "st", ".il": "il", ".ld": "ld", ".fbd": "fbd", ".py": "python", ".cpp": "cpp"}
_LIMIT = 3 * 1024 * 1024


def _walk_error(exc: OSError) -> None:
    raise ToolError(f"Could not inspect engineering directory: {exc}") from exc


def _snapshot(root: Path) -> dict[str, bytes]:
    """Collect recognized artifacts; do not silently omit symlinked engineering paths."""
    for name in ("project.json", "library.json", "pous", "datatypes", "devices", "hmi"):
        path = root / name
        if path.is_symlink():
            raise ToolError(f"Symbolic link in engineering tree: {path.relative_to(root)}")
        if path.is_dir():
            for current, dirs, filenames in os.walk(path, onerror=_walk_error):
                for entry in dirs + filenames:
                    child = Path(current) / entry
                    if child.is_symlink():
                        raise ToolError(f"Symbolic link in engineering tree: {child.relative_to(root)}")
    paths = set(recognized_project_files(root))
    paths.update(list_source_files(root, "hmi", {".st", ".json"}))
    for folder in _FOLDERS:
        paths.update(list_source_files(root, f"pous/{folder}", {".json"}))
    files: dict[str, bytes] = {}
    remaining = _LIMIT
    for path in sorted(paths):
        if not is_contained(root, path) or path.is_symlink() or not path.is_file():
            raise ToolError("Engineering file changed during native snapshot")
        try:
            with path.open("rb") as handle:
                content = handle.read(remaining + 1)
        except OSError as exc:
            raise ToolError(f"Could not read engineering file: {exc}") from exc
        remaining -= len(content)
        if remaining < 0:
            raise ToolError("Native project snapshot exceeds the size limit")
        files[path.relative_to(root).as_posix()] = content
    return files


def inspect_native_project(
    project_path: str, *, query: str = "", kind: str = ""
) -> dict[str, Any]:
    """Parse an exact, bounded snapshot; reject incomplete or lossy native models."""
    root, name, project_type, document, metadata = load_project_snapshot(project_path)
    files = _snapshot(root)
    if files.get("project.json") != metadata:
        raise ToolError("Project metadata changed during native snapshot")
    data = document.get("data")
    if isinstance(data, dict) and (
        "configurations" in data or data.get("pous") or data.get("dataTypes")
    ):
        raise ToolError("Unsupported legacy project format; migrate embedded project artifacts first")
    try:
        text = {key: value.decode("utf-8") for key, value in files.items()}
        for key, value in text.items():
            if key.endswith(".json") and not isinstance(json.loads(value), dict):
                raise ToolError(f"Expected a JSON object in {key}")
        raw: dict[str, Any] = {
            "projectJson": text["project.json"],
            "deviceConfig": text.get("devices/configuration.json", ""),
            "pinMapping": text.get("devices/pin-mapping.json", ""),
            "libraryManifest": text.get("library.json", ""),
        }
        groups = {
            "pouFiles": "pous/",
            "serverFiles": "devices/servers/",
            "remoteDeviceFiles": "devices/remote/",
            "dataTypeFiles": "datatypes/",
            "hmiFiles": "hmi/",
        }
        for group, prefix in groups.items():
            raw[group] = [
                {"relativePath": key, "content": value}
                for key, value in text.items() if key.startswith(prefix)
            ]
        expected = []
        seen: set[str] = set()
        for item in raw["pouFiles"]:
            path = Path(item["relativePath"])
            if path.suffix.lower() not in _LANGUAGES:
                raise ToolError(f"Unsupported legacy POU: {path}")
            if path.stem.casefold() in seen:
                raise ToolError(f"Duplicate POU identity: {path.stem}")
            seen.add(path.stem.casefold())
            language = _LANGUAGES[path.suffix.lower()]
            pou_kind = _FOLDERS[path.parts[1]]
            source = split_source(item["content"], pou_kind, path.stem, language)
            body = json.loads(source.body) if language in {"ld", "fbd"} else source.body.strip()
            expected.append({
                "name": path.stem, "kind": pou_kind, "language": language,
                "body": body, "returnType": source.return_type,
            })
        payload = json.dumps({"raw": raw, "expected": expected, "name": name, "type": project_type})
    except (UnicodeError, ValueError) as exc:
        raise ToolError(f"Invalid native project snapshot: {exc}") from exc
    result = invoke_native("project_model", payload, query=query, kind=kind)
    if files != _snapshot(root):
        raise ToolError("Project changed during native model inspection")
    if not isinstance(result, dict) or not isinstance(result.get("warnings"), list):
        raise ToolError("Invalid native project model result")
    result["name"] = name
    result["type"] = project_type
    result["content_hash"] = metadata_content_hash(
        metadata, files.get("library.json") if project_type == "plc-library" else None
    )
    if isinstance(result.get("summary"), dict):
        result["summary"]["files"] = sorted(files)
    return result
