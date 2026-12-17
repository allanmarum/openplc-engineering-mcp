"""Strict, read-only snapshot integration with the pinned Editor parser and store."""

import hashlib
import json
import os
from bisect import bisect_right
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.native_catalog import (
    inspect_library_references,
    select_semantic_archives,
)
from openplc_engineering_mcp.openplc.pou_namespace import LibraryPool, library_pool
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.project import (
    POU_DIRECTORIES,
    POU_LANGUAGES,
    ProjectType,
    is_contained,
    list_source_files,
    metadata_content_hash,
    parse_project_metadata,
    recognized_project_files,
    resolve_project_root,
)

_FOLDERS = {Path(directory).name: kind for kind, directory in POU_DIRECTORIES}
_LANGUAGES = POU_LANGUAGES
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


@dataclass(frozen=True)
class NativeProjectSnapshot:
    """A bounded byte snapshot, shared by native model projections and verification."""

    root: Path
    name: str
    project_type: ProjectType
    files: Mapping[str, bytes]

    @property
    def content_hash(self) -> str:
        """Preserve the public metadata-only optimistic-concurrency token."""
        return metadata_content_hash(
            self.files["project.json"],
            self.files.get("library.json") if self.project_type == "plc-library" else None,
        )

    @property
    def snapshot_hash(self) -> str:
        """Private full engineering revision; framed paths and bytes avoid ambiguity."""
        digest = hashlib.sha256(b"openplc-mcp-native-snapshot-v1\0")
        for path, content in sorted(self.files.items()):
            encoded = path.encode("utf-8")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
            digest.update(len(content).to_bytes(8, "big"))
            digest.update(content)
        return "sha256:" + digest.hexdigest()

    def verify_current(self) -> None:
        if self.files != _snapshot(self.root):
            raise ToolError("Project changed during native model inspection")


def capture_native_project(project_path: str) -> NativeProjectSnapshot:
    """Read metadata from the same bounded snapshot passed to the native parser."""
    root = resolve_project_root(project_path)
    files = _snapshot(root)
    if "project.json" not in files:
        raise ToolError(f'OpenPLC project not recognized: "{root}" does not contain project.json')
    name, project_type, document = parse_project_metadata(files["project.json"])
    data = document.get("data")
    if isinstance(data, dict) and (
        "configurations" in data or data.get("pous") or data.get("dataTypes")
    ):
        raise ToolError("Unsupported legacy project format; migrate embedded project artifacts first")
    return NativeProjectSnapshot(root, name, project_type, MappingProxyType(files))


def _native_payload(snapshot: NativeProjectSnapshot, *, include_model: bool) -> str:
    """Prepare native parser inputs and independent persisted POU identity/body checks."""
    try:
        text = {key: value.decode("utf-8") for key, value in snapshot.files.items()}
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
                "path": item["relativePath"],
                "body": body, "returnType": source.return_type,
                "header": source.header, "documentation": source.documentation,
                "declarations": source.declarations,
            })
        return json.dumps({
            "raw": raw, "expected": expected, "name": snapshot.name, "type": snapshot.project_type,
            "includeModel": include_model,
        })
    except (UnicodeError, ValueError) as exc:
        raise ToolError(f"Invalid native project snapshot: {exc}") from exc


def _validate_result(
    result: Any, snapshot: NativeProjectSnapshot, *, query: str, include_model: bool
) -> dict[str, Any]:
    """Reject missing or ill-shaped bridge projections before consumers can use them."""
    if not isinstance(result, dict):
        raise ToolError("Invalid native project model result")
    warnings = result.get("warnings")
    if not isinstance(warnings, list) or not all(isinstance(item, str) for item in warnings):
        raise ToolError("Invalid native project model warnings")
    if warnings:
        # A partial model must never be treated as an authoritative projection.
        return {"warnings": warnings}
    required = ["summary"]
    if query:
        required.append("evidence")
    if include_model:
        required.append("model")
    if any(not isinstance(result.get(key), dict) for key in required):
        raise ToolError("Incomplete native project model result")
    summary = result["summary"]
    if summary.get("name") != snapshot.name or summary.get("type") != snapshot.project_type:
        raise ToolError("Invalid native project summary identity")
    for key in ("datatypes", "global_variables"):
        if not isinstance(summary.get(key), list) or not all(isinstance(x, str) for x in summary[key]):
            raise ToolError("Invalid native project summary collection")
    for key, fields in (
        ("pous", ("programs", "function_blocks", "functions")),
        ("execution", ("tasks", "program_instances")),
    ):
        group = summary.get(key)
        if not isinstance(group, dict) or any(
            not isinstance(group.get(field), list) or not all(isinstance(x, str) for x in group[field])
            for field in fields
        ):
            raise ToolError("Invalid native project summary collection")
    io = summary.get("io")
    if "io" not in summary or (
        snapshot.project_type == "plc-library" and io is not None
    ) or (
        snapshot.project_type == "plc-project" and (
            not isinstance(io, dict) or not isinstance(io.get("device_board"), str)
            or type(io.get("mapping_count")) is not int or io["mapping_count"] < 0
        )
    ):
        raise ToolError("Invalid native project I/O summary")
    if include_model:
        model = result["model"]
        arrays = ("pous", "dataTypes", "globalVariableLists", "libraries", "servers", "remoteDevices")
        if any(not isinstance(model.get(key), list) for key in arrays):
            raise ToolError("Invalid native engineering model collections")
        inspection = model.get("inspection")
        if not isinstance(inspection, dict) or any(
            not isinstance(inspection.get(key), list)
            for key in ("pouInterfaces", "datatypes", "libraries", "pouSignatures")
        ):
            raise ToolError("Invalid native inspection projections")
        configuration = inspection.get("configuration")
        if not isinstance(configuration, dict) or any(
            key not in configuration for key in ("execution", "globals", "gvls", "io", "communication")
        ):
            raise ToolError("Invalid native configuration projections")
        resource = model.get("resource")
        if not isinstance(resource, dict) or any(
            not isinstance(resource.get(key), list) for key in ("tasks", "instances", "globalVariables")
        ):
            raise ToolError("Invalid native engineering resource")
        if not isinstance(model.get("deviceConfiguration"), dict) or not isinstance(
            model.get("devicePinMapping"), dict
        ):
            raise ToolError("Invalid native device configuration")
    return result


def inspect_native_project(
    project_path: str, *, query: str = "", kind: str = "", include_model: bool = False,
    _snapshot: NativeProjectSnapshot | None = None,
) -> dict[str, Any]:
    """Return a verified native projection; detailed model data is private and opt-in."""
    snapshot = _snapshot or capture_native_project(project_path)
    if snapshot.root != resolve_project_root(project_path):
        raise ToolError("Native project snapshot belongs to a different project")
    payload = _native_payload(snapshot, include_model=include_model)
    result = invoke_native("project_model", payload, query=query, kind=kind)
    snapshot.verify_current()
    result = _validate_result(result, snapshot, query=query, include_model=include_model)
    result["name"] = snapshot.name
    result["type"] = snapshot.project_type
    result["root"] = str(snapshot.root)
    result["content_hash"] = snapshot.content_hash
    result["snapshot_hash"] = snapshot.snapshot_hash
    if isinstance(result.get("summary"), dict):
        result["summary"]["files"] = sorted(snapshot.files)
    return result


ScopedKind = Literal[
    "fb_instance", "local_read", "local_write", "local_inout", "local_reference",
    "local_part_read", "local_part_write", "local_part_inout",
    "global_read", "global_write", "global_inout",
    "library_function", "library_fb_instance", "library_method",
]


@dataclass(frozen=True)
class NativeScopedSite:
    path: str
    line: int
    column: int
    name: str
    kind: ScopedKind
    target: str | None = None


@dataclass(frozen=True)
class NativeTypeDependency:
    """Native datatype declaration identity, not a body coordinate."""

    path: str
    target: str
    target_path: str


@dataclass(frozen=True)
class NativeLibraryCallable:
    library: str
    version: str
    name: str
    kind: Literal["library_function", "library_function_block", "library_method"]

    @property
    def qualified_name(self) -> str:
        return f"{self.library}::{self.name}"


@dataclass(frozen=True)
class NativeMemberSite:
    """Navigation to a verified project formal or terminal member declaration."""

    path: str
    line: int
    column: int
    target: str
    target_path: str
    target_kind: Literal["local_variable", "data_type_member"]
    role: Literal["read", "write", "inout"]
    anchor: Literal["named_argument", "positional_call", "member_root"]


@dataclass(frozen=True)
class NativeGraphSite:
    """A native direct graph access anchored to a persisted node identity."""

    path: str
    name: str
    node_id: str
    rung_id: str
    role: Literal["read", "write"]
    is_global: bool = False


@dataclass(frozen=True)
class NativeGraphPin:
    name: str
    direction: Literal["input", "output"]
    anchor: Literal["connected", "wired", "rail"]
    actual: str | None
    proof: str
    result: bool
    actual_global: bool = False


@dataclass(frozen=True)
class NativeGraphBlock:
    """Verified callable identity and the persisted associations of one block node."""

    path: str
    node_id: str
    rung_id: str
    target: str
    target_kind: Literal["pou", "builtin_function_block", "library_function_block"]
    target_path: str | None
    instance: str | None
    pins: tuple[NativeGraphPin, ...]


@dataclass(frozen=True)
class NativeCallEvidence:
    """Qualified ST calls and scoped variables tied to one immutable snapshot."""

    snapshot: NativeProjectSnapshot | None
    sites: frozenset[tuple[str, int, int, str]]
    status: str
    scoped: tuple[NativeScopedSite, ...] = ()
    types: tuple[NativeTypeDependency, ...] = ()
    libraries: tuple[NativeLibraryCallable, ...] = ()
    pool: LibraryPool | None = None
    members: tuple[NativeMemberSite, ...] = ()
    graph: tuple[NativeGraphSite, ...] = ()
    graph_blocks: tuple[NativeGraphBlock, ...] = ()

    def verify_current(self) -> None:
        if self.snapshot is not None:
            self.snapshot.verify_current()
        if self.pool is not None and library_pool() != self.pool:
            raise ToolError("Native library pool changed during reference inspection")


@dataclass(frozen=True)
class _BodyCoordinates:
    lines: list[str]
    line_starts: list[int]
    body: str
    body_start: int
    body_lines: list[int]


def _line_starts(text: str) -> list[int]:
    return [0, *(index + 1 for index, char in enumerate(text) if char == "\n")]


def _body_coordinates(snapshot: NativeProjectSnapshot, path: str) -> _BodyCoordinates:
    raw = snapshot.files.get(path)
    source_path = Path(path)
    if raw is None or len(source_path.parts) < 3 or source_path.suffix.lower() != ".st":
        raise ToolError("Invalid native reference source identity")
    kind = _FOLDERS.get(source_path.parts[1])
    if kind is None:
        raise ToolError("Invalid native reference source kind")
    content = raw.decode("utf-8")
    envelope = split_source(content, kind, source_path.stem, "st")
    body = envelope.body.strip("\r\n")
    leading = len(envelope.body) - len(envelope.body.lstrip("\r\n"))
    start = len(envelope.documentation + envelope.header + envelope.declarations) + leading
    return _BodyCoordinates(content.split("\n"), _line_starts(content), body, start, _line_starts(body))


def _body_call_position(
    coordinates: _BodyCoordinates, path: str, line: int, column: int, name: str
) -> tuple[str, int, int, str]:
    """Translate a native persisted-file UTF-16 position to an exact body token."""
    if not 1 <= line <= len(coordinates.lines) or column < 1:
        raise ToolError("Invalid native reference source position")
    encoded = coordinates.lines[line - 1].encode("utf-16-le")
    if (column - 1) * 2 >= len(encoded):
        raise ToolError("Invalid native reference source column")
    prefix = encoded[:(column - 1) * 2].decode("utf-16-le")
    relative = coordinates.line_starts[line - 1] + len(prefix) - coordinates.body_start
    body = coordinates.body
    end = relative + len(name)
    if relative < 0 or body[relative:end].casefold() != name.casefold():
        raise ToolError("Native reference position does not identify the persisted body token")
    if ((relative and (body[relative - 1].isalnum() or body[relative - 1] == "_"))
            or (end < len(body) and (body[end].isalnum() or body[end] == "_"))):
        raise ToolError("Native reference position does not identify a whole identifier")
    body_line = bisect_right(coordinates.body_lines, relative)
    return path, body_line, relative - coordinates.body_lines[body_line - 1] + 1, name.casefold()


def inspect_native_call_sites(project_path: str) -> NativeCallEvidence:
    """Read-only scoped reference analyzer; failures are incomplete evidence, never absence."""
    try:
        snapshot = capture_native_project(project_path)
        payload = _native_payload(snapshot, include_model=False)
        document = json.loads(snapshot.files["project.json"])
        refs = inspect_library_references(document)
        pool, selected = select_semantic_archives(refs)
        if selected:
            model = json.loads(payload)
            model["libraryArchives"] = [
                {"name": item.name, "version": item.version, "source": item.source} for item in selected
            ]
            payload = json.dumps(model)
        result = invoke_native("call_bindings", payload)
        snapshot.verify_current()
        if pool is not None and library_pool() != pool:
            raise ToolError("Native library pool changed during semantic inspection")
        if not isinstance(result, dict) or result.get("status") not in {
            "analyzed", "analysis_errors", "unsupported",
        } or not isinstance(result.get("reason"), str) or not isinstance(result.get("bindings"), list):
            raise ToolError("Invalid native call binding projection")
        if len(result["bindings"]) > 10000:
            raise ToolError("Invalid native call binding projection")
        type_bindings = result.get("typeBindings", [])
        if not isinstance(type_bindings, list) or len(type_bindings) > 10000:
            raise ToolError("Invalid native datatype binding projection")
        library_symbols = result.get("librarySymbols", [])
        if not isinstance(library_symbols, list) or len(library_symbols) > 10000:
            raise ToolError("Invalid native library callable projection")
        member_bindings = result.get("memberBindings", [])
        if not isinstance(member_bindings, list) or len(result["bindings"]) + len(member_bindings) > 10000:
            raise ToolError("Invalid native member binding projection")
        graph_bindings = result.get("graphBindings", [])
        if not isinstance(graph_bindings, list) or len(graph_bindings) > 10000:
            raise ToolError("Invalid native graph binding projection")
        graph_blocks = result.get("graphBlocks", [])
        if not isinstance(graph_blocks, list) or len(graph_bindings) + len(graph_blocks) > 10000:
            raise ToolError("Invalid native graph block projection")
        if result["status"] != "analyzed":
            if (result["bindings"] or type_bindings or library_symbols or member_bindings
                    or graph_bindings or graph_blocks):
                raise ToolError("Incomplete native analysis returned call bindings")
            return NativeCallEvidence(None, frozenset(), result["status"] + ": " + result["reason"])
        allowed = {
            (archive.name, archive.version, name.casefold(), kind)
            for archive in selected for name, kind in archive.pous
        }
        allowed.update(
            (archive.name, archive.version, f"{owner}.{name}".casefold(), "method")
            for archive in selected for owner, name in archive.methods
        )
        library_index: dict[tuple[str, str, str, str], NativeLibraryCallable] = {}

        def library_identity(value: Any) -> NativeLibraryCallable:
            if not isinstance(value, dict) or not all(
                isinstance(value.get(key), str) for key in ("library", "version", "name", "kind")
            ):
                raise ToolError("Invalid native library callable identity")
            native_kind = value["kind"]
            if native_kind not in {"library_function", "library_fb_instance", "library_method"}:
                raise ToolError("Invalid native library callable kind")
            archive_kind = (
                "function" if native_kind == "library_function"
                else "method" if native_kind == "library_method" else "function-block"
            )
            key = (value["library"], value["version"], value["name"].casefold(), archive_kind)
            parts = value["name"].split(".")
            if (
                key not in allowed or "::" in value["library"]
                or len(parts) != (2 if native_kind == "library_method" else 1)
                or not all(part.isidentifier() for part in parts)
            ):
                raise ToolError("Native callable is not in the verified selected archive")
            kind: Literal["library_function", "library_function_block", "library_method"] = (
                "library_function" if native_kind == "library_function"
                else "library_method" if native_kind == "library_method" else "library_function_block"
            )
            return NativeLibraryCallable(value["library"], value["version"], value["name"], kind)

        for value in library_symbols:
            identity = library_identity(value)
            key = (identity.library, identity.version, identity.name.casefold(), identity.kind)
            if key in library_index:
                raise ToolError("Ambiguous native library callable projection")
            library_index[key] = identity
        sites: set[tuple[str, int, int, str]] = set()
        scoped: set[NativeScopedSite] = set()
        coordinates: dict[str, _BodyCoordinates] = {}
        global_kinds = {"global_read", "global_write", "global_inout"}
        for binding in result["bindings"]:
            if not isinstance(binding, dict) or not isinstance(binding.get("name"), str):
                raise ToolError("Invalid native call binding")
            location = binding.get("location")
            if not isinstance(location, dict) or not isinstance(location.get("path"), str) or (
                type(location.get("line")) is not int or type(location.get("column")) is not int
            ):
                raise ToolError("Invalid native call binding location")
            path = location["path"]
            name = binding["name"]
            kind = binding.get("kind")
            if not name or not (name.isidentifier() or (
                kind in global_kinds and len(name.split(".")) == 2
                and all(part.isidentifier() for part in name.split("."))
            )):
                raise ToolError("Invalid native reference identifier")
            if path not in coordinates:
                coordinates[path] = _body_coordinates(snapshot, path)
            position = _body_call_position(
                coordinates[path], path, location["line"], location["column"], name,
            )
            if kind == "function":
                sites.add(position)
                continue
            if kind not in {
                "fb_instance", "local_read", "local_write", "local_inout", "local_reference",
                "local_part_read", "local_part_write", "local_part_inout",
                "library_function", "library_fb_instance", "library_method", *global_kinds,
            }:
                raise ToolError("Invalid native scoped reference kind")
            target_name = None
            if kind == "fb_instance":
                target = binding.get("target")
                if not isinstance(target, dict) or not isinstance(target.get("name"), str) or (
                    not isinstance(target.get("path"), str)
                ):
                    raise ToolError("Invalid native FB instance target")
                target_path = Path(target["path"])
                if (target["path"] not in snapshot.files or len(target_path.parts) < 3
                        or target_path.parts[:2] != ("pous", "function-blocks")
                        or target_path.stem != target["name"]
                        or target_path.suffix.lower() not in (".st", ".ld", ".fbd")):
                    raise ToolError("Invalid native FB declaration identity")
                target_name = target["name"]
            if kind in {"library_function", "library_fb_instance", "library_method"}:
                identity = library_identity(binding.get("target"))
                key = (identity.library, identity.version, identity.name.casefold(), identity.kind)
                if library_index.get(key) != identity or (
                    kind == "library_function" and identity.kind != "library_function"
                ) or (kind == "library_fb_instance" and identity.kind != "library_function_block") or (
                    kind == "library_method" and identity.kind != "library_method"
                ):
                    raise ToolError("Unverified native library call target")
                if kind == "library_function" and name.casefold() != identity.name.casefold():
                    raise ToolError("Native function token differs from archive declaration")
                target_name = identity.qualified_name
            scoped.add(NativeScopedSite(
                path, position[1], position[2], name, cast(ScopedKind, kind), target_name,
            ))
        ordered = tuple(sorted(
            scoped, key=lambda x: (x.path, x.line, x.column, x.kind, x.name, x.target or ""),
        ))
        types: set[NativeTypeDependency] = set()
        for binding in type_bindings:
            if not isinstance(binding, dict) or not isinstance(binding.get("path"), str):
                raise ToolError("Invalid native datatype source identity")
            source = Path(binding["path"])
            target = binding.get("target")
            if (
                len(source.parts) < 3 or source.parts[0] != "pous" or source.parts[1] not in _FOLDERS
                or source.suffix.lower() not in (".st", ".ld", ".fbd")
                or binding["path"] not in snapshot.files
                or not isinstance(target, dict) or not isinstance(target.get("name"), str)
                or not isinstance(target.get("path"), str)
            ):
                raise ToolError("Invalid native datatype reference identity")
            target_path = Path(target["path"])
            if (
                target["path"] not in snapshot.files or len(target_path.parts) < 2
                or target_path.parts[0] != "datatypes" or target_path.suffix.lower() != ".dt"
                or target_path.stem != target["name"]
            ):
                raise ToolError("Invalid native datatype target identity")
            types.add(NativeTypeDependency(binding["path"], target["name"], target["path"]))
        members: set[NativeMemberSite] = set()
        for binding in member_bindings:
            if not isinstance(binding, dict) or not isinstance(binding.get("name"), str):
                raise ToolError("Invalid native member binding")
            name = binding["name"]
            location, target = binding.get("location"), binding.get("target")
            if (
                not name.isidentifier() or not isinstance(location, dict)
                or not isinstance(location.get("path"), str)
                or type(location.get("line")) is not int or type(location.get("column")) is not int
                or not isinstance(target, dict) or not all(
                    isinstance(target.get(key), str) for key in ("owner", "member", "path")
                )
            ):
                raise ToolError("Invalid native member reference identity")
            owner, member, target_path = target["owner"], target["member"], Path(target["path"])
            anchor, role = binding.get("anchor"), binding.get("role")
            if (
                not owner.isidentifier() or not member.isidentifier() or target_path.stem != owner
                or target["path"] not in snapshot.files
                or role not in ("read", "write", "inout")
                or anchor not in ("named_argument", "positional_call", "member_root")
                or (anchor == "named_argument" and name.casefold() != member.casefold())
            ):
                raise ToolError("Invalid native member target identity")
            target_kind: Literal["local_variable", "data_type_member"]
            if (len(target_path.parts) >= 3 and target_path.parts[0] == "pous"
                    and target_path.parts[1] in ("functions", "function-blocks")
                    and target_path.suffix.lower() in (".st", ".ld", ".fbd")):
                target_kind = "local_variable"
                if anchor == "member_root" and target_path.parts[1] != "function-blocks":
                    raise ToolError("Invalid native FB member target")
            elif (len(target_path.parts) >= 2 and target_path.parts[0] == "datatypes"
                    and target_path.suffix.lower() == ".dt" and anchor == "member_root"):
                target_kind = "data_type_member"
            else:
                raise ToolError("Invalid native member declaration path")
            path = location["path"]
            if path not in coordinates:
                coordinates[path] = _body_coordinates(snapshot, path)
            position = _body_call_position(
                coordinates[path], path, location["line"], location["column"], name,
            )
            members.add(NativeMemberSite(
                path, position[1], position[2], f"{owner}.{member}", target["path"], target_kind,
                cast(Literal["read", "write", "inout"], role),
                cast(Literal["named_argument", "positional_call", "member_root"], anchor),
            ))
        # Recheck every persisted node/rung/pin/edge anchor against the
        # exact captured bytes, independently of native UI normalization.
        graph_sites: set[NativeGraphSite] = set()
        graph_nodes: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
        graph_rungs: dict[str, dict[str, dict[str, Any]]] = {}

        def graph_node(path: str, rung_id: str, node_id: str) -> dict[str, Any]:
            source = Path(path)
            if (
                len(source.parts) < 3 or source.parts[0] != "pous" or source.parts[1] not in _FOLDERS
                or source.suffix.lower() not in (".ld", ".fbd") or path not in snapshot.files
            ):
                raise ToolError("Invalid native graph reference source")
            if path not in graph_nodes:
                language = _LANGUAGES[source.suffix.lower()]
                envelope = split_source(
                    snapshot.files[path].decode("utf-8"), _FOLDERS[source.parts[1]], source.stem, language,
                )
                body = json.loads(envelope.body)
                if not isinstance(body, dict) or body.get("name") != source.stem:
                    raise ToolError("Invalid native graph body identity")
                rungs = body["rungs"] if language == "ld" else [body["rung"]]
                nodes: dict[tuple[str, str], dict[str, Any]] = {}
                indexed_rungs: dict[str, dict[str, Any]] = {}
                for rung in rungs:
                    rid = rung.get("id", "rung-0" if language == "fbd" else None)
                    if not isinstance(rid, str) or not rid or rid in indexed_rungs:
                        raise ToolError("Invalid native graph rung identity")
                    indexed_rungs[rid] = rung
                    for node in rung["nodes"]:
                        key = (rid, node["id"])
                        if key in nodes:
                            raise ToolError("Duplicate native graph node identity")
                        nodes[key] = node
                graph_nodes[path] = nodes
                graph_rungs[path] = indexed_rungs
            node = graph_nodes[path].get((rung_id, node_id))
            if not node:
                raise ToolError("Native graph node is absent from the persisted source")
            return node

        def same_name(left: Any, right: Any) -> bool:
            return isinstance(left, str) and isinstance(right, str) and left.casefold() == right.casefold()

        def verify_global(name: str, cached: dict[str, Any], write: bool) -> None:
            """Independently match projected graph globals to the captured metadata."""
            parts = name.split(".")
            if len(parts) not in (1, 2) or not all(part.isidentifier() for part in parts):
                raise ToolError("Invalid native graph global identity")
            data = document.get("data", {})
            qualifier = ""
            if len(parts) == 1:
                variables = data.get("configuration", {}).get("resource", {}).get("globalVariables", [])
            else:
                lists = [
                    entry for entry in data.get("globalVariableLists", [])
                    if same_name(entry["name"].strip(), parts[0])
                ]
                if len(lists) != 1:
                    raise ToolError("Ambiguous native graph GVL identity")
                variables = lists[0].get("variables", [])
                qualifier = lists[0].get("qualifier") or ""
            matches = [v for v in variables if same_name(v["name"].strip(), parts[-1])]
            if len(matches) != 1:
                raise ToolError("Native graph global is absent or ambiguous in persisted metadata")
            variable = matches[0]
            declared_type, cached_type = variable["type"], cached.get("type", {})
            if (
                declared_type.get("definition") != "base-type" or cached_type.get("definition") != "base-type"
                or not same_name(declared_type["value"].strip(), cached_type.get("value"))
                or (write and (
                    (variable.get("flag") or "").casefold() == "constant"
                    or qualifier.casefold() == "constant"
                    or (variable.get("location") or "").upper().startswith("%I")
                ))
            ):
                raise ToolError("Native graph global type or write role differs from stored metadata")

        for binding in graph_bindings:
            if not isinstance(binding, dict) or not all(
                isinstance(binding.get(key), str) and binding[key]
                for key in ("path", "name", "nodeId", "rungId", "role")
            ):
                raise ToolError("Invalid native graph reference identity")
            path = binding["path"]
            role, name = binding["role"], binding["name"]
            is_global = binding.get("global", False)
            if (role not in ("read", "write") or type(is_global) is not bool
                    or (not is_global and not name.isidentifier())):
                raise ToolError("Invalid native graph reference role")
            node = graph_node(path, binding["rungId"], binding["nodeId"])
            if node.get("type") not in (
                ("contact", "input-variable") if role == "read" else ("coil", "output-variable")
            ):
                raise ToolError("Invalid native graph node access role")
            variable = node.get("data", {}).get("variable", {})
            if not same_name(variable.get("name"), name):
                raise ToolError("Native graph variable differs from persisted node")
            if is_global:
                verify_global(name, variable, role == "write")
            graph_sites.add(NativeGraphSite(
                path, name, binding["nodeId"], binding["rungId"],
                cast(Literal["read", "write"], role), is_global,
            ))

        block_sites: list[NativeGraphBlock] = []
        block_keys: set[tuple[str, str, str]] = set()
        work = len(graph_bindings) + len(graph_blocks)
        for block in graph_blocks:
            if not isinstance(block, dict) or not all(
                isinstance(block.get(key), str) and block[key]
                for key in ("path", "nodeId", "rungId", "typeName", "target", "targetKind")
            ) or not isinstance(block.get("pins"), list):
                raise ToolError("Invalid native graph block identity")
            path, rung_id, node_id = block["path"], block["rungId"], block["nodeId"]
            block_key = (path, rung_id, node_id)
            if block_key in block_keys:
                raise ToolError("Duplicate native graph block binding")
            block_keys.add(block_key)
            node = graph_node(path, rung_id, node_id)
            data = node.get("data", {})
            variant = data.get("variant", {})
            type_name = block["typeName"]
            kind = variant.get("type")
            target, target_kind, target_path = block["target"], block["targetKind"], block.get("targetPath")
            instance = block.get("instance")
            if (node.get("type") != "block" or not type_name.isidentifier()
                    or not same_name(variant.get("name"), type_name)
                    or kind not in ("function", "function-block")
                    or not isinstance(variant.get("variables"), list)):
                raise ToolError("Native graph block differs from persisted variant")
            if kind == "function-block":
                if not isinstance(instance, str) or not instance.isidentifier() or not same_name(
                    data.get("variable", {}).get("name"), instance
                ):
                    raise ToolError("Native graph instance differs from persisted instance")
            elif instance is not None:
                raise ToolError("Function block binding incorrectly carries an instance")
            if target_kind == "pou":
                if not isinstance(target_path, str) or target_path not in snapshot.files:
                    raise ToolError("Invalid native graph callee path")
                physical = Path(target_path)
                folder = "function-blocks" if kind == "function-block" else "functions"
                if (physical.parts[:2] != ("pous", folder)
                        or physical.suffix.lower() not in (".st", ".ld", ".fbd")
                        or physical.stem != target or not same_name(type_name, target)):
                    raise ToolError("Invalid native graph callee identity")
            elif target_kind == "builtin_function_block":
                if target_path is not None or kind != "function-block" or not same_name(type_name, target):
                    raise ToolError("Invalid native builtin graph target")
            elif target_kind == "library_function_block":
                identities = [
                    identity for identity in library_index.values()
                    if identity.qualified_name == target and identity.kind == "library_function_block"
                    and same_name(identity.name, type_name)
                ]
                if target_path is not None or kind != "function-block" or len(identities) != 1:
                    raise ToolError("Invalid native selected-library graph target")
            else:
                raise ToolError("Invalid native graph target kind")

            work += len(block["pins"])
            if work > 10000:
                raise ToolError("Native graph binding projection exceeds the result limit")
            verified_pins: set[NativeGraphPin] = set()
            for pin in block["pins"]:
                if not isinstance(pin, dict) or not isinstance(pin.get("name"), str):
                    raise ToolError("Invalid native graph pin")
                name, direction, anchor, actual = (
                    pin["name"], pin.get("direction"), pin.get("anchor"), pin.get("actual"),
                )
                result_pin = pin.get("result")
                actual_global = pin.get("global", False)
                if (
                    not name.isidentifier() or direction not in ("input", "output")
                    or anchor not in ("connected", "wired", "rail") or type(result_pin) is not bool
                    or (result_pin and (kind != "function" or name.upper() != "OUT" or direction != "output"))
                    or type(actual_global) is not bool
                    or (anchor == "rail" and (actual is not None or actual_global))
                    or (anchor != "rail" and (
                        not isinstance(actual, str) or (not actual_global and not actual.isidentifier())
                    ))
                ):
                    raise ToolError("Invalid native graph pin identity")
                matching_pins = [
                    item for item in variant["variables"]
                    if same_name(item.get("name"), name) and item.get("class") == direction
                ]
                if len(matching_pins) != 1:
                    raise ToolError("Native graph pin differs from persisted variant")
                handle = matching_pins[0]["name"]
                if anchor == "connected":
                    connection_index = pin.get("connectionIndex")
                    conns = data.get("connectedVariables")
                    if (not path.lower().endswith(".ld") or type(connection_index) is not int
                            or not isinstance(conns, list) or not 0 <= connection_index < len(conns)):
                        raise ToolError("Invalid native connected-variable anchor")
                    conn = conns[connection_index]
                    if (conn.get("handleId") != handle or conn.get("type") != direction
                            or not same_name(conn.get("variable", {}).get("name"), actual)):
                        raise ToolError("Native connected variable differs from persisted pin")
                    if actual_global:
                        if not isinstance(actual, str):
                            raise ToolError("Invalid native global variable anchor")
                        verify_global(actual, conn["variable"], direction == "output")
                    proof = str(connection_index)
                else:
                    proof = pin.get("edgeId")
                    rung = graph_rungs[path][rung_id]
                    edges = [edge for edge in rung["edges"] if edge.get("id") == proof]
                    if not isinstance(proof, str) or not proof or len(edges) != 1:
                        raise ToolError("Invalid native graph wire anchor")
                    edge = edges[0]
                    side = "target" if direction == "input" else "source"
                    other = "source" if direction == "input" else "target"
                    if edge.get(side) != node_id or edge.get(side + "Handle") != handle:
                        raise ToolError("Native graph edge differs from persisted pin")
                    peer = graph_node(path, rung_id, edge[other])
                    if anchor == "rail":
                        if not path.lower().endswith(".ld") or peer.get("type") not in (
                            "powerRail", "contact", "coil"
                        ):
                            raise ToolError("Invalid native ladder rail anchor")
                    elif (
                        not path.lower().endswith(".fbd")
                        or peer.get("type") != (
                            "input-variable" if direction == "input" else "output-variable"
                        )
                        or not same_name(peer.get("data", {}).get("variable", {}).get("name"), actual)
                    ):
                        raise ToolError("Native graph wire differs from persisted variable endpoint")
                    if actual_global:
                        if not isinstance(actual, str):
                            raise ToolError("Invalid native global variable anchor")
                        verify_global(actual, peer["data"]["variable"], direction == "output")
                verified_pins.add(NativeGraphPin(
                    name, cast(Literal["input", "output"], direction),
                    cast(Literal["connected", "wired", "rail"], anchor),
                    actual, proof, result_pin, actual_global,
                ))
            block_sites.append(NativeGraphBlock(
                path, node_id, rung_id, target,
                cast(Literal["pou", "builtin_function_block", "library_function_block"], target_kind),
                target_path, instance,
                tuple(sorted(verified_pins, key=lambda x: (x.name, x.direction, x.anchor, x.proof))),
            ))
        return NativeCallEvidence(
            snapshot, frozenset(sites), "analyzed: " + result["reason"], ordered,
            tuple(sorted(types, key=lambda x: (x.path, x.target.casefold(), x.target_path))),
            tuple(sorted(library_index.values(), key=lambda x: x.qualified_name.casefold())), pool,
            tuple(sorted(members, key=lambda x: (x.path, x.line, x.column, x.target, x.role, x.anchor))),
            tuple(sorted(graph_sites, key=lambda x: (
                x.path, x.rung_id, x.node_id, x.name, x.role, x.is_global,
            ))),
            tuple(sorted(block_sites, key=lambda x: (x.path, x.rung_id, x.node_id))),
        )
    except (ToolError, UnicodeError, OSError, ValueError, KeyError, TypeError, AttributeError):
        return NativeCallEvidence(
            None, frozenset(), "incomplete: native call projection could not be verified",
        )
