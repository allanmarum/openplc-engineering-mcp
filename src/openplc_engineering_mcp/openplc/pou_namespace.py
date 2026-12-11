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

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.project import get_configuration_resource

_MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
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
class LibraryArchive:
    name: str
    version: str
    pous: tuple[tuple[str, str], ...]
    methods: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class LibraryPool:
    revisions: dict[str, str]
    library_names: frozenset[str]
    symbols: frozenset[str]
    archives: dict[str, LibraryArchive]


def read_pool_file(path: Path) -> bytes:
    """Read trusted data with a bound; reject links and non-regular files."""
    if path.is_symlink() or not path.is_file() or path.resolve(strict=True) != path:
        raise ToolError(f"Unsafe native library file: {path}")
    with path.open("rb") as handle:
        raw = handle.read(_MAX_ARCHIVE_BYTES + 1)
    if len(raw) > _MAX_ARCHIVE_BYTES:
        raise ToolError(f"Native library file exceeds the size limit: {path.name}")
    return raw


def _native_archive(raw: bytes, path: Path) -> tuple[LibraryArchive, set[str]]:
    try:
        model = invoke_native("library_manifest", raw.decode("utf-8"))
    except (UnicodeError, ToolError) as exc:
        raise ToolError(f"Invalid native library archive: {path.name}: {exc}") from exc
    if not isinstance(model, dict):
        raise ToolError("Invalid native library manifest result")
    name, version, pous, symbols = (model.get(key) for key in ("name", "version", "pous", "symbols"))
    if not isinstance(name, str) or not name.strip() or not isinstance(version, str) or not version:
        raise ToolError("Invalid native library manifest identity")
    if not isinstance(pous, list) or not all(
        isinstance(pou, dict) and isinstance(pou.get("name"), str)
        and pou.get("type") in ("function", "function-block")
        for pou in pous
    ):
        raise ToolError("Invalid native library callable inventory")
    if not isinstance(symbols, list) or not all(isinstance(item, str) and item for item in symbols):
        raise ToolError("Invalid native library exported symbols")
    methods = model.get("methods", [])
    if not isinstance(methods, list) or not all(
        isinstance(method, dict) and isinstance(method.get("owner"), str)
        and isinstance(method.get("name"), str)
        for method in methods
    ):
        raise ToolError("Invalid native library method inventory")
    return LibraryArchive(
        name, version, tuple((pou["name"], pou["type"]) for pou in pous),
        tuple((method["owner"], method["name"]) for method in methods),
    ), set(symbols)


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
    catalog: dict[str, LibraryArchive] = {}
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
                    raw = read_pool_file(path)
                    revisions[str(path)] = hashlib.sha256(raw).hexdigest()
                    value = parse_json_object(raw, str(path))
                    if path == root / "registry.json":
                        registries.append((root, value))
                        continue
                    archives.add(path)
                    manifest = value.get("manifest")
                    if not isinstance(manifest, dict):
                        raise ToolError(f"Native library archive has no manifest: {path}")
                    native, exports = _native_archive(raw, path)
                    if native.name != _name(manifest, str(path)) or (
                        "version" in manifest and native.version != manifest["version"]
                    ):
                        raise ToolError(f"Native library manifest identity mismatch: {path}")
                    catalog[str(path)] = native
                    library_names.add(native.name.casefold())
                    symbols.update(symbol.casefold() for symbol in exports)
                    # Preserve additional conservative raw-manifest reservations,
                    # including globals not represented by the native UI catalog.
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
            native = catalog[str(path)]
            if native.name != name or entry.get("version") != native.version:
                raise ToolError(f"Native library registry identity mismatch: {name}")
    return LibraryPool(revisions, frozenset(library_names), frozenset(symbols), catalog)


def select_declared_archives(pool: LibraryPool, names: list[str]) -> dict[str, LibraryArchive]:
    """Select explicit library names via the native opt-in selector.

    Ambiguous names must not reach the native last-match-wins map. This is
    selection within the configured pool, not proof of full compiler availability.
    """
    if not names:
        return {}
    candidates: dict[str, list[LibraryArchive]] = {name: [] for name in names}
    for archive in pool.archives.values():
        if archive.name in candidates:
            candidates[archive.name].append(archive)
    unique = {name: matches[0] for name, matches in candidates.items() if len(matches) == 1}
    payload = {
        "names": names,
        "archives": [{"name": archive.name, "version": archive.version} for archive in unique.values()],
    }
    result = invoke_native("library_selection", json.dumps(payload))
    if not isinstance(result, dict):
        raise ToolError("Invalid native library selection result")
    archives, missing = result.get("archives"), result.get("missing")
    if not isinstance(archives, list) or not isinstance(missing, list):
        raise ToolError("Invalid native library selection result")
    selected: dict[str, LibraryArchive] = {}
    for entry in archives:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            raise ToolError("Invalid native selected archive")
        name = entry["name"]
        if name in selected or name not in unique or entry.get("version") != unique[name].version:
            raise ToolError("Native library selection differs from the verified pool")
        selected[name] = unique[name]
    if (
        selected.keys() != unique.keys()
        or not all(isinstance(name, str) for name in missing)
        or set(missing) != candidates.keys() - unique.keys()
    ):
        raise ToolError("Incomplete native library selection result")
    return selected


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
    active_libraries = _records(data.get("libraries"), "project.json libraries")
    active_names = [_name(library, "project.json library") for library in active_libraries]
    selected = select_declared_archives(pool, active_names)
    for library, library_name in zip(active_libraries, active_names, strict=True):
        if library_name.casefold() not in pool.library_names:
            raise ToolError(f"Native library namespace incomplete: missing active library {library_name}")
        version = library.get("version")
        if version is not None and not isinstance(version, str):
            raise ToolError(f"Invalid active library version: {library_name}")
        # The pinned native build selects by name, not version. A different
        # version with the same name is also ambiguous for mutation, even when
        # a read-only exact-version signature projection can be identified.
        archive = selected.get(library_name)
        if archive is None or (version and archive.version != version):
            raise ToolError(
                f"Native library namespace incomplete: missing or ambiguous active library {library_name}"
            )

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

    # A GVL also owns its generated backing struct name. Use the actual
    # native namespace rule; neither the physical inventory nor list_symbols
    # alone can prove that this generated name is free.
    resource = get_configuration_resource(project) or {}
    projected = {
        "gvls": [{"name": _name(item, "global variable list")}
                 for item in _records(data.get("globalVariableLists"), "global variable lists")],
        "globals": [{"name": _name(item, "resource global")}
                    for item in _records(resource.get("globalVariables"), "resource globals")],
        "libraries": [
            {"name": archive.name, "pous": [{"name": n, "type": t} for n, t in archive.pous]}
            for archive in pool.archives.values()
        ],
    }
    collision = invoke_native("namespace_collision", json.dumps(projected), name=name)
    if collision is not None:
        if not isinstance(collision, str) or not collision:
            raise ToolError("Invalid native namespace collision result")
        raise ToolError(f'Engineering name already exists: "{name}" ({collision})')
