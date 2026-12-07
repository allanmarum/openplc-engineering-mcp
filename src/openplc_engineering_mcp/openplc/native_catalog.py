"""Native engineering vocabulary and library signature projections."""

import hashlib
import os
from pathlib import Path
from typing import TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_namespace import library_pool, parse_json_object


class Signature(TypedDict):
    library: str
    pins: list[dict[str, str]]


class BuiltinCatalog(TypedDict):
    elementary_types: list[str]
    functions: dict[str, list[Signature]]
    function_blocks: dict[str, list[Signature]]


def builtin_catalog() -> BuiltinCatalog:
    """Get canonical types, keywords and real bundled library signatures."""
    result = invoke_native("builtin_catalog", "")
    if not isinstance(result, dict):
        raise ToolError("Invalid native catalog response")
    return cast(BuiltinCatalog, result)

def installed_library_details(name: str, version: str | None) -> dict[str, object]:
    """Resolve an exact opt-in archive from the configured trusted pool, never the project."""
    if not os.environ.get("OPENPLC_MCP_LIBRARY_ROOTS", "").strip():
        return {"signatures": "not_available_without_editor_library_pool"}
    try:
        pool = library_pool()
        matches: list[bytes] = []
        for filename, digest in pool.revisions.items():
            path = Path(filename)
            if path.suffix.lower() != ".stlib":
                continue
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ToolError("Native library pool changed during inspection")
            manifest = parse_json_object(raw, str(path)).get("manifest")
            if (
                isinstance(manifest, dict)
                and manifest.get("name") == name
                and (version is None or manifest.get("version") == version)
            ):
                matches.append(raw)
        if len(matches) != 1:
            return {"signatures": "missing_or_ambiguous_installed_archive"}
        catalog = invoke_native("library_catalog", matches[0].decode("utf-8"))
        if (
            not isinstance(catalog, dict) or catalog.get("name") != name
            or not isinstance(catalog.get("pous"), list)
        ):
            raise ToolError("Invalid native library catalog response")
        return {
            "signatures": "available",
            "installed_version": catalog.get("version"),
            "pous": catalog["pous"],
        }
    except (OSError, UnicodeError, ToolError) as exc:
        return {"signatures": "unavailable", "reason": str(exc)}
