"""Native engineering vocabulary and installed library signature projections."""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_namespace import (
    LibraryPool,
    library_pool,
    read_pool_file,
    select_declared_archives,
)


class Signature(TypedDict):
    library: str
    pins: list[dict[str, str]]


class BuiltinCatalog(TypedDict):
    elementary_types: list[str]
    functions: dict[str, list[Signature]]
    function_blocks: dict[str, list[Signature]]


class LibraryReference(TypedDict):
    name: str
    version: str | None


def _valid_pins(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(pin, dict) and all(isinstance(pin.get(key), str) for key in ("name", "class", "type"))
        for pin in value
    )


def builtin_catalog() -> BuiltinCatalog:
    """Get canonical types, keywords and real bundled library signatures."""
    result = invoke_native("builtin_catalog", "")
    if not isinstance(result, dict):
        raise ToolError("Invalid native catalog response")
    types = result.get("elementary_types")
    if not isinstance(types, list) or not all(isinstance(name, str) for name in types):
        raise ToolError("Invalid native elementary types")
    for kind in ("functions", "function_blocks"):
        index = result.get(kind)
        if not isinstance(index, dict) or not all(
            isinstance(name, str) and isinstance(signatures, list) and all(
                isinstance(signature, dict) and isinstance(signature.get("library"), str)
                and _valid_pins(signature.get("pins")) for signature in signatures
            ) for name, signatures in index.items()
        ):
            raise ToolError("Invalid native callable catalog")
    return cast(BuiltinCatalog, result)


def inspect_library_references(project: dict[str, object]) -> list[LibraryReference]:
    """Project the native reference schema, preserving unspecified versions."""
    data = project.get("data")
    refs = data.get("libraries") if isinstance(data, dict) else None
    if refs is None or refs == []:
        return []
    try:
        payload = json.dumps(refs, allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ToolError("Invalid persisted library references") from exc
    result = invoke_native("library_references", payload)
    if not isinstance(result, list) or not all(
        isinstance(item, dict) and isinstance(item.get("name"), str) and "version" in item
        and (item["version"] is None or isinstance(item["version"], str))
        for item in result
    ):
        raise ToolError("Invalid native library references")
    return cast(list[LibraryReference], result)


def _resolve(pool: LibraryPool, name: str, version: str | None) -> dict[str, object]:
    matches = [
        (path, archive) for path, archive in pool.archives.items()
        if archive.name == name and (version is None or archive.version == version)
    ]
    if len(matches) != 1:
        return {
            "signatures": "missing_or_ambiguous_installed_archive",
            "reason": "missing exact installed archive" if not matches else "ambiguous installed archives",
        }
    filename, archive = matches[0]
    raw = read_pool_file(Path(filename))
    if hashlib.sha256(raw).hexdigest() != pool.revisions[filename]:
        raise ToolError("Native library pool changed during inspection")
    result = invoke_native("library_catalog", raw.decode("utf-8"))
    if (
        not isinstance(result, dict) or result.get("name") != archive.name
        or result.get("version") != archive.version or not isinstance(result.get("pous"), list)
    ):
        raise ToolError("Invalid native library catalog response")
    pous = result["pous"]
    if not all(
        isinstance(pou, dict) and isinstance(pou.get("name"), str)
        and pou.get("kind") in ("function", "function-block") and pou.get("library") == archive.name
        and _valid_pins(pou.get("pins")) for pou in pous
    ) or sorted((pou["name"], pou["kind"]) for pou in pous) != sorted(archive.pous):
        raise ToolError("Incomplete native library callable catalog")
    return {"signatures": "available", "installed_version": archive.version, "pous": pous}


def installed_libraries_details(refs: list[LibraryReference]) -> list[dict[str, object]]:
    """Resolve all requested libraries against one verified trusted-pool snapshot."""
    if not refs:
        return []
    if not os.environ.get("OPENPLC_MCP_LIBRARY_ROOTS", "").strip():
        return [{"signatures": "not_available_without_editor_library_pool"} for _ in refs]
    try:
        pool = library_pool()
        selected = select_declared_archives(pool, [ref["name"] for ref in refs])
        details: list[dict[str, object]] = []
        for ref in refs:
            try:
                detail = _resolve(pool, ref["name"], ref["version"])
                if detail["signatures"] == "available" and ref["name"] not in selected:
                    # An exact version can identify archive metadata even when
                    # the active build name is not uniquely selectable.
                    detail["reason"] = "exact archive metadata only; active library name is ambiguous"
                details.append(detail)
            except (OSError, UnicodeError, ToolError) as exc:
                details.append({"signatures": "unavailable", "reason": str(exc)})
        # Verify membership as well as bytes: a new duplicate archive can
        # invalidate the uniqueness of a previously selected library.
        if library_pool() != pool:
            raise ToolError("Native library pool changed during inspection")
        return details
    except (OSError, UnicodeError, ToolError) as exc:
        return [{"signatures": "unavailable", "reason": str(exc)} for _ in refs]


def installed_library_details(name: str, version: str | None) -> dict[str, object]:
    """Compatibility helper for one exact installed library reference."""
    return installed_libraries_details([{"name": name, "version": version}])[0]


@dataclass(frozen=True)
class SemanticArchive:
    """Verified native archive bytes and inventory; never a project-supplied path."""

    name: str
    version: str
    source: str
    pous: tuple[tuple[str, str], ...]
    methods: tuple[tuple[str, str], ...] = ()


def select_semantic_archives(
    refs: list[LibraryReference],
) -> tuple[LibraryPool | None, tuple[SemanticArchive, ...]]:
    """Capture explicitly enabled archives with the Stage 4 native selector.

    Exact-version metadata alone is insufficient if multiple installed versions
    share the active name. A changed pool or incomplete selection is not proof.
    """
    if not refs:
        return None, ()
    names = [ref["name"] for ref in refs]
    if len({name.casefold() for name in names}) != len(names):
        raise ToolError("Ambiguous explicit library references")
    pool = library_pool()
    selected = select_declared_archives(pool, names)
    archives: list[SemanticArchive] = []
    remaining = 3 * 1024 * 1024
    for ref in refs:
        name, version = ref["name"], ref["version"]
        matches = [(path, archive) for path, archive in pool.archives.items()
                   if archive.name.casefold() == name.casefold()]
        archive = selected.get(name)
        if (
            archive is None or len(matches) != 1 or matches[0][1] != archive
            or (version is not None and version != archive.version)
        ):
            raise ToolError("Missing or ambiguous active semantic library archive")
        filename = matches[0][0]
        raw = read_pool_file(Path(filename))
        if hashlib.sha256(raw).hexdigest() != pool.revisions[filename]:
            raise ToolError("Native library pool changed during semantic inspection")
        remaining -= len(raw)
        if remaining < 0:
            raise ToolError("Selected semantic library archives exceed the size limit")
        archives.append(SemanticArchive(
            name, archive.version, raw.decode("utf-8"), archive.pous, archive.methods,
        ))
    return pool, tuple(archives)
