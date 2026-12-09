"""Project engineering symbol discovery for read-oriented navigation."""

from typing import Literal, TypedDict, cast

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.execution import get_execution_configuration
from openplc_engineering_mcp.openplc.io import get_io_configuration
from openplc_engineering_mcp.openplc.native_catalog import builtin_catalog, installed_library_details
from openplc_engineering_mcp.openplc.native_configuration import inspect_communication, inspect_gvls
from openplc_engineering_mcp.openplc.project import load_project_document
from openplc_engineering_mcp.openplc.variables import (
    VariableInfo,
    list_global_variables,
)

SymbolKind = Literal[
    "elementary_type",
    "data_type",
    "global_variable_list",
    "global_variable",
    "builtin_function",
    "builtin_function_block",
    "library",
    "task",
    "program_instance",
    "io_alias",
    "communication_object",
    "pou",
]


class SymbolInfo(TypedDict):
    """One discoverable engineering symbol."""

    kind: SymbolKind
    name: str
    qualified_name: str
    detail: dict[str, object]


class ListSymbolsResult(TypedDict):
    """Engineering symbol discovery result with completeness metadata."""

    symbols: list[SymbolInfo]
    completeness: Literal["complete", "partial"]
    limitations: list[str]


_KIND_SET: frozenset[str] = frozenset(
    {
        "elementary_type",
        "data_type",
        "global_variable_list",
        "global_variable",
        "builtin_function",
        "builtin_function_block",
        "library",
        "task",
        "program_instance",
        "io_alias",
        "communication_object",
        "pou",
    }
)


def _variable_detail(variable: VariableInfo) -> dict[str, object]:
    return {
        "class": variable["class"],
        "type": variable["type"],
        "location": variable["location"],
        "initial_value": variable["initial_value"],
        "documentation": variable["documentation"],
    }


def _gvl_symbols(project: dict[str, object]) -> list[SymbolInfo]:
    symbols: list[SymbolInfo] = []
    for entry in inspect_gvls(project):
        name = entry["name"]
        variables = entry["variables"]
        symbols.append({
            "kind": "global_variable_list",
            "name": name,
            "qualified_name": name,
            "detail": {
                "qualifier": entry["qualifier"],
                "documentation": entry["documentation"],
                "variable_count": len(variables),
            },
        })
        for item in variables:
            member = item["name"]
            symbols.append({
                "kind": "global_variable",
                "name": member,
                "qualified_name": f"{name}.{member}",
                "detail": {
                    **_variable_detail(cast(VariableInfo, item)),
                    "container": "global_variable_list",
                    "container_name": name,
                },
            })
    return symbols


def _library_symbols(project: dict[str, object]) -> list[SymbolInfo]:
    data = project.get("data")
    if not isinstance(data, dict):
        return []
    libraries = data.get("libraries")
    if libraries is None:
        return []
    if not isinstance(libraries, list):
        raise ToolError("project.json data.libraries must be an array")
    symbols: list[SymbolInfo] = []
    for index, entry in enumerate(libraries):
        if not isinstance(entry, dict):
            raise ToolError(f"library reference at index {index} is not an object")
        name = entry.get("name")
        version = entry.get("version")
        if not isinstance(name, str) or not name.strip():
            raise ToolError(f"library reference at index {index} is missing a name")
        version = version if isinstance(version, str) and version else None
        symbols.append(
            {
                "kind": "library",
                "name": name.strip(),
                "qualified_name": name.strip(),
                "detail": {
                    "version": version,
                    "scope": "opt_in",
                    **installed_library_details(name.strip(), version),
                },
            }
        )
    return symbols


def _pou_symbols(project_path: str) -> list[SymbolInfo]:
    from openplc_engineering_mcp.openplc.pous import list_pous

    symbols: list[SymbolInfo] = []
    for pou in list_pous(project_path):
        symbols.append(
            {
                "kind": "pou",
                "name": pou["name"],
                "qualified_name": pou["name"],
                "detail": {
                    "type": pou["type"],
                    "language": pou["language"],
                    "path": pou["path"],
                },
            }
        )
    return symbols


def list_symbols(
    project_path: str,
    kinds: list[str] | None = None,
) -> ListSymbolsResult:
    """Discover recognized engineering symbols in a project.

    Indexes elementary types, project data types, named GVLs, resource globals,
    built-in function/FB names, opt-in library references, Tasks, Program
    Instances, active I/O aliases, communication objects, and POUs.

    Bundled signatures come directly from native archives. Optional library
    references remain partial until their installed archive can be resolved.
    """
    if kinds is not None:
        if not isinstance(kinds, list):
            raise ToolError("kinds must be a list of symbol kind strings")
        for kind in kinds:
            if kind not in _KIND_SET:
                raise ToolError(f'Unknown symbol kind: "{kind}"')
        selected = set(kinds)
    else:
        selected = set(_KIND_SET)

    root, _, _, project = load_project_document(project_path)

    limitations: list[str] = [
        "Built-in names and available signatures come from the pinned native registry and bundled archives; "
        "editor keyword-only entries may have no signature.",
        "Opt-in library signatures require a uniquely matched archive in the configured native pool; "
        "missing, ambiguous or invalid archives are reported explicitly.",
        "Dynamic Python/C++ references are not resolved.",
    ]

    symbols: list[SymbolInfo] = []
    builtin_kinds = {"elementary_type", "builtin_function", "builtin_function_block"}
    catalog = builtin_catalog() if selected & builtin_kinds else None

    if "elementary_type" in selected and catalog is not None:
        symbols.extend(
            {
                "kind": "elementary_type",
                "name": name,
                "qualified_name": name,
                "detail": {"source": "strucpp iec-types registry (pinned)"},
            }
            for name in catalog["elementary_types"]
        )

    if "builtin_function" in selected and catalog is not None:
        symbols.extend(
            {
                "kind": "builtin_function",
                "name": name,
                "qualified_name": name,
                "detail": {"source": "native Editor / bundled .stlib", "signatures": signatures},
            }
            for name, signatures in catalog["functions"].items()
        )

    if "builtin_function_block" in selected and catalog is not None:
        symbols.extend(
            {
                "kind": "builtin_function_block",
                "name": name,
                "qualified_name": name,
                "detail": {"source": "native Editor / bundled .stlib", "signatures": signatures},
            }
            for name, signatures in catalog["function_blocks"].items()
        )

    if "data_type" in selected:
        for data_type in list_datatypes(project_path):
            symbols.append(
                {
                    "kind": "data_type",
                    "name": data_type["name"],
                    "qualified_name": data_type["name"],
                    "detail": dict(data_type),
                }
            )

    if "global_variable_list" in selected or "global_variable" in selected:
        gvl_symbols = _gvl_symbols(project)
        if "global_variable_list" in selected:
            symbols.extend(item for item in gvl_symbols if item["kind"] == "global_variable_list")
        if "global_variable" in selected:
            symbols.extend(item for item in gvl_symbols if item["kind"] == "global_variable")

    if "global_variable" in selected:
        # Resource-level globals (class global, no GVL container).
        existing_gvl_members = {
            item["qualified_name"].lower()
            for item in symbols
            if item["kind"] == "global_variable"
        }
        for variable in list_global_variables(project_path):
            qualified = variable["name"]
            if qualified.lower() in existing_gvl_members:
                continue
            symbols.append(
                {
                    "kind": "global_variable",
                    "name": variable["name"],
                    "qualified_name": qualified,
                    "detail": {
                        **_variable_detail(variable),
                        "container": "resource",
                    },
                }
            )

    if "library" in selected:
        symbols.extend(_library_symbols(project))

    if "task" in selected or "program_instance" in selected:
        execution = get_execution_configuration(project_path)
        if "task" in selected:
            for task in execution["tasks"]:
                symbols.append(
                    {
                        "kind": "task",
                        "name": task["name"],
                        "qualified_name": task["name"],
                        "detail": dict(task),
                    }
                )
        if "program_instance" in selected:
            for instance in execution["program_instances"]:
                symbols.append(
                    {
                        "kind": "program_instance",
                        "name": instance["name"],
                        "qualified_name": instance["name"],
                        "detail": dict(instance),
                    }
                )

    if "io_alias" in selected:
        project_type = project.get("meta", {})
        project_type_value = (
            project_type.get("type") if isinstance(project_type, dict) else None
        )
        if project_type_value == "plc-project":
            io_config = get_io_configuration(project_path)
            for point in io_config["io_points"]:
                alias = point.get("alias")
                if not alias:
                    continue
                symbols.append(
                    {
                        "kind": "io_alias",
                        "name": alias,
                        "qualified_name": alias,
                        "detail": {
                            "pin": point["pin"],
                            "pin_type": point["pin_type"],
                            "address": point["address"],
                        },
                    }
                )

    if "communication_object" in selected:
        symbols.extend(cast(list[SymbolInfo], inspect_communication(root, project)))

    if "pou" in selected:
        symbols.extend(_pou_symbols(project_path))

    # Stable ordering: kind then qualified name.
    kind_order = {kind: index for index, kind in enumerate(sorted(_KIND_SET))}
    symbols.sort(
        key=lambda item: (
            kind_order.get(item["kind"], 999),
            item["qualified_name"].lower(),
            item["name"],
        )
    )

    return {
        "symbols": symbols,
        "completeness": "partial",
        "limitations": limitations,
    }
