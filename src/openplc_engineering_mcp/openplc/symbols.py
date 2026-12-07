"""Project engineering symbol discovery for read-oriented navigation."""

from typing import Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.execution import get_execution_configuration
from openplc_engineering_mcp.openplc.io import get_io_configuration
from openplc_engineering_mcp.openplc.native_catalog import builtin_catalog, installed_library_details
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


def _project_variable_detail(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        return {}
    type_obj = value.get("type")
    declared = ""
    if isinstance(type_obj, dict) and isinstance(type_obj.get("value"), str):
        declared = type_obj["value"]
    location = value.get("location")
    initial = value.get("initialValue")
    documentation = value.get("documentation")
    return {
        "class": "global",
        "type": declared,
        "location": location if isinstance(location, str) and location else None,
        "initial_value": initial if isinstance(initial, str) and initial else None,
        "documentation": documentation if isinstance(documentation, str) and documentation else None,
    }


def _gvl_symbols(project: dict[str, object]) -> list[SymbolInfo]:
    data = project.get("data")
    if not isinstance(data, dict):
        return []
    lists = data.get("globalVariableLists")
    if lists is None:
        return []
    if not isinstance(lists, list):
        raise ToolError("project.json data.globalVariableLists must be an array")

    symbols: list[SymbolInfo] = []
    for index, entry in enumerate(lists):
        if not isinstance(entry, dict):
            raise ToolError(f"global variable list at index {index} is not an object")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ToolError(f"global variable list at index {index} is missing a name")
        gvl_name = name.strip()
        variables = entry.get("variables")
        if variables is None:
            variables = []
        if not isinstance(variables, list):
            raise ToolError(f'global variable list "{gvl_name}" variables must be an array')
        qualifier = entry.get("qualifier")
        documentation = entry.get("documentation")
        symbols.append(
            {
                "kind": "global_variable_list",
                "name": gvl_name,
                "qualified_name": gvl_name,
                "detail": {
                    "qualifier": qualifier if isinstance(qualifier, str) and qualifier else None,
                    "documentation": (
                        documentation if isinstance(documentation, str) and documentation else None
                    ),
                    "variable_count": len(variables),
                },
            }
        )
        for item in variables:
            if not isinstance(item, dict):
                continue
            member = item.get("name")
            if not isinstance(member, str) or not member.strip():
                continue
            symbols.append(
                {
                    "kind": "global_variable",
                    "name": member.strip(),
                    "qualified_name": f"{gvl_name}.{member.strip()}",
                    "detail": {
                        **_project_variable_detail(item),
                        "container": "global_variable_list",
                        "container_name": gvl_name,
                    },
                }
            )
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


def _communication_symbols(project: dict[str, object]) -> list[SymbolInfo]:
    data = project.get("data")
    if not isinstance(data, dict):
        return []
    symbols: list[SymbolInfo] = []

    servers = data.get("servers")
    if servers is None:
        servers = []
    if not isinstance(servers, list):
        raise ToolError("project.json data.servers must be an array")
    for index, server in enumerate(servers):
        if not isinstance(server, dict):
            raise ToolError(f"server at index {index} is not an object")
        protocol = server.get("protocol")
        name = server.get("name") or f"server-{index}"
        if not isinstance(name, str):
            name = f"server-{index}"
        detail: dict[str, object] = {
            "protocol": protocol if isinstance(protocol, str) else None,
            "object_type": "server",
        }
        address_space = None
        config = server.get("config")
        if isinstance(config, dict):
            address_space = config.get("addressSpace")
        if isinstance(address_space, dict):
            nodes = address_space.get("nodes")
            if isinstance(nodes, list):
                detail["opcua_nodes"] = [
                    {
                        "nodeId": node.get("nodeId") if isinstance(node, dict) else None,
                        "pouName": node.get("pouName") if isinstance(node, dict) else None,
                        "variablePath": node.get("variablePath") if isinstance(node, dict) else None,
                    }
                    for node in nodes
                    if isinstance(node, dict)
                ]
        symbols.append(
            {
                "kind": "communication_object",
                "name": name,
                "qualified_name": f"server/{name}",
                "detail": detail,
            }
        )

    remotes = data.get("remoteDevices")
    if remotes is None:
        remotes = []
    if not isinstance(remotes, list):
        raise ToolError("project.json data.remoteDevices must be an array")
    for index, remote in enumerate(remotes):
        if not isinstance(remote, dict):
            raise ToolError(f"remote device at index {index} is not an object")
        protocol = remote.get("protocol")
        name = remote.get("name") or f"remote-{index}"
        if not isinstance(name, str):
            name = f"remote-{index}"
        detail = {
            "protocol": protocol if isinstance(protocol, str) else None,
            "object_type": "remote_device",
        }
        config = remote.get("config")
        if isinstance(config, dict):
            io_groups = config.get("ioGroups")
            if isinstance(io_groups, list):
                detail["io_points"] = [
                    {
                        "id": point.get("id") if isinstance(point, dict) else None,
                        "name": point.get("name") if isinstance(point, dict) else None,
                        "iecLocation": point.get("iecLocation") if isinstance(point, dict) else None,
                        "alias": point.get("alias") if isinstance(point, dict) else None,
                    }
                    for group in io_groups
                    if isinstance(group, dict)
                    for point in (group.get("points") or group.get("ioPoints") or [])
                    if isinstance(point, dict)
                ]
        symbols.append(
            {
                "kind": "communication_object",
                "name": name,
                "qualified_name": f"remote/{name}",
                "detail": detail,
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
    del root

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
        symbols.extend(_communication_symbols(project))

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
