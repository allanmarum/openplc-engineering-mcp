"""Native engineering vocabulary and library signature projections."""

from typing import TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native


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
