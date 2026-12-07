"""OpenPLC project-defined data type inspection."""

from typing import Literal, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.project import list_source_files, load_project_document


class StructureField(TypedDict):
    name: str
    type: str
    initial_value: str | None
    documentation: str | None


class EnumeratedDataTypeInfo(TypedDict):
    name: str
    kind: Literal["enumerated"]
    values: list[str]
    initial_value: str | None


class StructureDataTypeInfo(TypedDict):
    name: str
    kind: Literal["structure"]
    fields: list[StructureField]


class ArrayDataTypeInfo(TypedDict):
    name: str
    kind: Literal["array"]
    base_type: str
    dimensions: list[str]
    initial_value: str | None


DataTypeInfo = EnumeratedDataTypeInfo | StructureDataTypeInfo | ArrayDataTypeInfo


def list_datatypes(project_path: str) -> list[DataTypeInfo]:
    """List project-defined data types from the current OpenPLC .dt format."""
    root, _, _, project = load_project_document(project_path)
    data_type_files = list_source_files(root, "datatypes", {".dt"})

    if not data_type_files:
        data = project.get("data")
        if isinstance(data, dict) and data.get("dataTypes"):
            raise ToolError(
                "Unsupported OpenPLC project format: data types must be stored in datatypes/*.dt"
            )
        return []

    data_types: list[DataTypeInfo] = []
    for path in data_type_files:
        expected_name = path.stem
        try:
            content = path.read_text(encoding="utf-8")
            result = invoke_native("parse_datatype", content, name=expected_name)
            if not isinstance(result, dict):
                raise ToolError("Invalid native data type result")
            data_types.append(cast(DataTypeInfo, result))
        except (OSError, UnicodeError, ToolError) as exc:
            raise ToolError(f'Could not read data type "{expected_name}": {exc}') from exc

    return sorted(data_types, key=lambda data_type: data_type["name"].casefold())
