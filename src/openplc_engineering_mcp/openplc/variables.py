"""OpenPLC POU and resource variable extraction."""

from typing import Literal, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.pous import read_pou_source
from openplc_engineering_mcp.openplc.project import get_configuration_resource, load_project_document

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


def _optional_text(value: object, field: str) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise ValueError(f'project variable field "{field}" must be a string or null')
    stripped = value.strip()
    return stripped or None


def _project_variable_type(value: object) -> str:
    if not isinstance(value, dict):
        raise ValueError("project variable declared type must be an object")

    type_value = value.get("value")
    declared_type = type_value.strip() if isinstance(type_value, str) else ""
    if not declared_type:
        raise ValueError("project variable is missing a declared type")
    return declared_type


def _global_variable(value: object, index: int) -> VariableInfo:
    if not isinstance(value, dict):
        raise ValueError(f"global variable at index {index} is not an object")

    name = value.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"global variable at index {index} is missing a name")

    return {
        "name": name.strip(),
        "class": "global",
        "type": _project_variable_type(value.get("type")),
        "location": _optional_text(value.get("location"), "location"),
        "initial_value": _optional_text(value.get("initialValue"), "initialValue"),
        "documentation": _optional_text(value.get("documentation"), "documentation"),
    }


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
    """List the resource-level global variables of an OpenPLC project in stored order."""
    _, _, _, project = load_project_document(project_path)
    resource = get_configuration_resource(project)
    if resource is None:
        return []

    raw_variables = resource.get("globalVariables", [])
    if not isinstance(raw_variables, list):
        raise ToolError("project.json global variables must be an array")

    try:
        return [_global_variable(variable, index) for index, variable in enumerate(raw_variables)]
    except ValueError as exc:
        raise ToolError(f"Could not read global variables: {exc}") from exc
