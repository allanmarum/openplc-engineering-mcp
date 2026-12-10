"""OpenPLC POU and resource variable extraction."""

from typing import Literal, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.native_configuration import inspect_resource
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.pous import read_pou_source

VariableClass = Literal["input", "output", "inOut", "external", "local", "temp", "global"]
VariableInfo = TypedDict(
    "VariableInfo",
    {
        "name": str,
        "class": VariableClass,
        "type": str,
        "location": str | None,
        "initial_value": str | None,
        "documentation": str | None,
    },
)


def list_variables(project_path: str, pou_name: str) -> list[VariableInfo]:
    """List variables using the upstream parser, without parsing or executing the body."""
    pou, _, content = read_pou_source(project_path, pou_name)
    try:
        source = split_source(content, pou["type"], pou["name"], pou["language"])
        if not source.declarations.strip():
            return []
        result = invoke_native("parse_variables", source.declarations)
        if not isinstance(result, list):
            raise ToolError("Invalid native variable result")
        return cast(list[VariableInfo], result)
    except ToolError as exc:
        raise ToolError(f'Could not read variables for POU "{pou["name"]}": {exc}') from exc


def list_global_variables(project_path: str) -> list[VariableInfo]:
    """List resource globals via native schemas, retaining their public stored-text projection."""
    return cast(list[VariableInfo], inspect_resource(project_path, "globals"))
