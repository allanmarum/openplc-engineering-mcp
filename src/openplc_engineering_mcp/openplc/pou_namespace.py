"""Inspect the trusted native library pool and on-disk workspace namespace.

The configured roots must describe the same pool as the pinned Editor.
They are server configuration, never MCP tool arguments. Read archives as
data; do not import, compile, or execute their contents.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

_LIBRARY_ROOTS_ENV = "OPENPLC_MCP_LIBRARY_ROOTS"


def parse_json_object(raw: bytes, label: str) -> dict[str, Any]:
    """Decode JSON with duplicate-key rejection for mutation-time decisions."""
    def object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"duplicate JSON key {key!r}")
            result[key] = value
        return result

    try:
        value = json.loads(raw, object_pairs_hook=object_pairs)
    except (ValueError, UnicodeError) as exc:
        raise ToolError(f"Could not inspect {label}: {exc}") from exc
    if not isinstance(value, dict):
        raise ToolError(f"Could not inspect {label}: expected a JSON object")
    return value


def _records(value: object, label: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ToolError(f"Could not inspect {label}: expected an array")
    result: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ToolError(f"Could not inspect {label}: expected objects")
        result.append(item)
    return result


def _name(record: dict[str, Any], label: str) -> str:
    name = record.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError(f"Could not inspect {label}: missing name")
    return name


@dataclass(frozen=True)
class LibraryPool:
    revisions: dict[str, str]
    library_names: frozenset[str]
    symbols: frozenset[str]


def _walk_error(exc: OSError) -> None:
    raise ToolError(f"Could not inspect native library pool: {exc}") from exc


def library_pool() -> LibraryPool:
    """Read every archive in the explicitly configured, complete native pool."""
    roots: set[Path] = set()
    for entry in os.environ.get(_LIBRARY_ROOTS_ENV, "").split(os.pathsep):
        if not entry.strip():
            continue
        path = Path(entry.strip()).expanduser()
        if not path.is_absolute():
            raise ToolError(f"{_LIBRARY_ROOTS_ENV} entries must be absolute directories")
        try:
            path = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ToolError(f"Could not resolve native library root: {exc}") from exc
        if not path.is_dir():
            raise ToolError(f"Native library root is not a directory: {path}")
        roots.add(path)
    if not roots:
        raise ToolError(
            f"Native library namespace unavailable: configure {_LIBRARY_ROOTS_ENV} "
            "with the complete Editor library pool before creating new identities"
        )

    revisions: dict[str, str] = {}
    library_names: set[str] = set()
    symbols: set[str] = set()
    registries: list[tuple[Path, dict[str, Any]]] = []
    archives: set[Path] = set()
    try:
        for root in sorted(roots):
            for current, dirs, names in os.walk(root, onerror=_walk_error):
                for entry in dirs + names:
                    path = Path(current) / entry
                    if path.is_symlink():
                        raise ToolError(f"Symbolic link in native library pool: {path}")
                for entry in names:
                    path = Path(current) / entry
                    if path.suffix.lower() != ".stlib" and path != root / "registry.json":
                        continue
                    if not path.is_file():
                        raise ToolError(f"Non-regular native library file: {path}")
                    raw = path.read_bytes()
                    revisions[str(path)] = hashlib.sha256(raw).hexdigest()
                    value = parse_json_object(raw, str(path))
                    if path == root / "registry.json":
                        registries.append((root, value))
                        continue
                    archives.add(path)
                    manifest = value.get("manifest")
                    if not isinstance(manifest, dict):
                        raise ToolError(f"Native library archive has no manifest: {path}")
                    library_names.add(_name(manifest, str(path)).casefold())
                    for key in ("functions", "functionBlocks", "types", "globals"):
                        for record in _records(manifest.get(key), f"{path} manifest.{key}"):
                            symbols.add(_name(record, f"{path} manifest.{key}").casefold())
                    constants = value.get("globalConstants", {})
                    if not isinstance(constants, dict):
                        raise ToolError(f"Invalid globalConstants in native library archive: {path}")
                    symbols.update(name.casefold() for name in constants)
    except OSError as exc:
        raise ToolError(f"Could not inspect native library pool: {exc}") from exc

    if not archives:
        raise ToolError("Native library namespace unavailable: no .stlib archives in configured roots")
    for root, registry in registries:
        entries = registry.get("libraries")
        if not isinstance(entries, dict):
            raise ToolError(f"Invalid native library registry: {root / 'registry.json'}")
        for name, entry in entries.items():
            raw_path = entry.get("stlibPath") if isinstance(entry, dict) else None
            if not isinstance(raw_path, str):
                raise ToolError(f"Native library registry entry has no archive: {name}")
            path = Path(raw_path)
            if not path.is_absolute() or path not in archives or not path.is_relative_to(root):
                raise ToolError(f"Native library registry archive is missing or unsafe: {name}")
    return LibraryPool(revisions, frozenset(library_names), frozenset(symbols))


def _communication_names(record: dict[str, Any], label: str) -> set[str]:
    names = {_name(record, label).casefold()}
    ethercat = record.get("ethercatConfig")
    if ethercat is not None:
        if not isinstance(ethercat, dict):
            raise ToolError(f"Could not inspect EtherCAT configuration: {label}")
        for device in _records(ethercat.get("devices"), f"{label} EtherCAT devices"):
            names.add(_name(device, label).casefold())
    return names


def check_native_namespace(
    snapshot: dict[str, bytes], pool: LibraryPool, name: str
) -> None:
    """Check names missed by the read-only, deliberately partial symbol index."""
    folded = name.casefold()
    if folded in pool.symbols:
        raise ToolError(f'Engineering name already exists: "{name}" (native library symbol)')

    project = parse_json_object(snapshot["project.json"], "project.json")
    data = project.get("data") or {}
    if not isinstance(data, dict):
        raise ToolError("project.json data must be an object")
    if data.get("pous"):
        raise ToolError("Legacy embedded POUs must be migrated by the Editor before POU mutation")
    for library in _records(data.get("libraries"), "project.json libraries"):
        library_name = _name(library, "project.json library")
        if library_name.casefold() not in pool.library_names:
            raise ToolError(f"Native library namespace incomplete: missing active library {library_name}")

    reserved: set[str] = set()
    for key in ("servers", "remoteDevices"):
        for record in _records(data.get(key), f"project.json {key}"):
            reserved.update(_communication_names(record, f"project.json {key}"))
    for relative, raw in snapshot.items():
        path = Path(relative)
        if relative.startswith("pous/") and path.suffix.lower() == ".json":
            raise ToolError(f"Legacy POU must be migrated by the Editor before mutation: {relative}")
        if relative.startswith("hmi/") and path.suffix.lower() == ".st":
            reserved.add(path.stem.casefold())
        if relative.startswith(("devices/servers/", "devices/remote/")) and path.suffix.lower() == ".json":
            reserved.add(path.stem.casefold())
            reserved.update(_communication_names(parse_json_object(raw, relative), relative))
    if folded in reserved:
        raise ToolError(f'Engineering name already exists: "{name}" (native workspace element)')
