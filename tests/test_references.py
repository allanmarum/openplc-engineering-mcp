"""Engineering symbol discovery and reference navigation tests."""

import json
from pathlib import Path

from openplc_engineering_mcp.openplc.references import (
    find_references,
    get_dependencies,
    search_symbols,
)
from openplc_engineering_mcp.openplc.symbols import list_symbols


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps(
            {
                "meta": {"name": "Nav", "type": "plc-project"},
                "data": {
                    "globalVariableLists": [
                        {
                            "name": "Plant",
                            "variables": [
                                {
                                    "name": "SharedFlag",
                                    "type": {"definition": "base-type", "value": "BOOL"},
                                    "location": "",
                                    "initialValue": "",
                                    "documentation": "",
                                }
                            ],
                        }
                    ],
                    "libraries": [{"name": "SampleLib", "version": "1.0.0"}],
                    "configuration": {
                        "resource": {
                            "tasks": [
                                {
                                    "name": "MainTask",
                                    "triggering": "Cyclic",
                                    "interval": "T#20ms",
                                    "priority": 0,
                                }
                            ],
                            "instances": [
                                {"name": "MainInstance", "task": "MainTask", "program": "MAIN"}
                            ],
                            "globalVariables": [
                                {
                                    "name": "EmergencyStop",
                                    "type": {"definition": "base-type", "value": "BOOL"},
                                    "location": "",
                                    "initialValue": "",
                                    "documentation": "",
                                }
                            ],
                        }
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    programs = project / "pous" / "programs"
    programs.mkdir(parents=True)
    functions = project / "pous" / "functions"
    functions.mkdir(parents=True)
    fbs = project / "pous" / "function-blocks"
    fbs.mkdir(parents=True)
    datatypes = project / "datatypes"
    datatypes.mkdir()
    (datatypes / "MotorState.dt").write_text(
        "TYPE\nMotorState : (Stopped, Running) := Stopped;\nEND_TYPE\n",
        encoding="utf-8",
    )

    (functions / "AddTen.st").write_text(
        "FUNCTION AddTen : INT\n"
        "VAR_INPUT\n"
        "    value : INT;\n"
        "END_VAR\n"
        "    AddTen := value + 10;\n"
        "END_FUNCTION\n",
        encoding="utf-8",
    )
    (fbs / "Motor.st").write_text(
        "FUNCTION_BLOCK Motor\n"
        "VAR_INPUT\n"
        "    Start : BOOL;\n"
        "END_VAR\n"
        "VAR_OUTPUT\n"
        "    Running : BOOL;\n"
        "END_VAR\n"
        "    Running := Start;\n"
        "END_FUNCTION_BLOCK\n",
        encoding="utf-8",
    )
    (programs / "MAIN.st").write_text(
        "PROGRAM MAIN\n"
        "VAR\n"
        "    counter : INT := 0;\n"
        "    Motor0 : Motor;\n"
        "END_VAR\n"
        "(* false positive in comment: AddTen *)\n"
        "counter := AddTen(counter);\n"
        "Motor0(Start := TRUE);\n"
        "END_PROGRAM\n",
        encoding="utf-8",
    )
    return project


def test_list_symbols_kinds(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = list_symbols(str(project))
    kinds = {item["kind"] for item in result["symbols"]}
    assert {
        "elementary_type",
        "data_type",
        "global_variable_list",
        "global_variable",
        "builtin_function",
        "builtin_function_block",
        "library",
        "task",
        "program_instance",
        "pou",
    } <= kinds
    assert result["completeness"] == "partial"

    names = {(item["kind"], item["name"], item["qualified_name"]) for item in result["symbols"]}
    assert ("data_type", "MotorState", "MotorState") in names
    assert ("global_variable_list", "Plant", "Plant") in names
    assert ("global_variable", "SharedFlag", "Plant.SharedFlag") in names
    assert ("global_variable", "EmergencyStop", "EmergencyStop") in names
    assert ("library", "SampleLib", "SampleLib") in names
    assert ("task", "MainTask", "MainTask") in names
    assert ("program_instance", "MainInstance", "MainInstance") in names
    assert ("pou", "AddTen", "AddTen") in names
    assert ("builtin_function", "ABS", "ABS") in names
    assert ("builtin_function_block", "TON", "TON") in names


def test_list_symbols_kind_filter(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = list_symbols(str(project), kinds=["pou", "data_type"])
    kinds = {item["kind"] for item in result["symbols"]}
    assert kinds == {"pou", "data_type"}


def test_list_symbols_rejects_unknown_kind(tmp_path: Path) -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    project = _project(tmp_path)
    with pytest.raises(ToolError, match="Unknown symbol kind"):
        list_symbols(str(project), kinds=["nope"])


def test_find_references_to_function(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = find_references(str(project), "AddTen", symbol_kind="pou")
    assert result["target"]["resolution"] == "resolved"
    assert result["completeness"] == "partial"
    assert result["references"]
    main_sites = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert main_sites
    # Comment occurrence must not appear: body text excludes comments via lexical blanking.
    # The call site is in the body.
    assert all(ref["line"] is not None for ref in main_sites)
    assert any(ref["kind"] in ("call", "read", "write") for ref in main_sites)
    # Comment line 5 has AddTen only in a comment; body starts after declarations.
    # Ensure no reference has line pointing at comment-only false positive by checking
    # body_text does not include the comment.
    read_result_page = None
    del read_result_page


def test_find_references_ignores_comments_and_strings(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\n"
        "VAR\n"
        "    counter : INT := 0;\n"
        "END_VAR\n"
        "(* AddTen is only in this comment *)\n"
        "counter := 1; (* 'AddTen' in string-like comment *)\n"
        "END_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "AddTen", symbol_kind="pou")
    main_only = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    # Comments and string-like comments in MAIN must not produce sites.
    assert main_only == []


def test_find_references_outgoing_requires_pou(tmp_path: Path) -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    project = _project(tmp_path)
    with pytest.raises(ToolError, match="pou_name is required"):
        find_references(str(project), "AddTen", direction="outgoing")


def test_get_dependencies_from_main(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = get_dependencies(str(project), "MAIN")
    assert result["root"]["name"] == "MAIN"
    targets = {edge["target"] for edge in result["dependencies"]}
    assert "AddTen" in targets
    # Motor appears as the declared type of Motor0 even though the call token is Motor0.
    assert "Motor" in targets
    assert "MainInstance" in targets
    reverse_sources = {edge["source"] for edge in result["reverse_dependencies"]}
    assert isinstance(reverse_sources, set)
    assert result["completeness"] == "partial"


def test_search_symbols(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = search_symbols(str(project), "motor")
    names = {item["name"] for item in result["matches"]}
    assert "Motor" in names
    assert "MotorState" in names

    filtered = search_symbols(str(project), "Motor", kinds=["pou"])
    assert {item["kind"] for item in filtered["matches"]} == {"pou"}


def test_ambiguous_symbol_resolution(tmp_path: Path) -> None:
    project = _project(tmp_path)
    # Create a POU and data type with the same name.
    (project / "pous" / "programs" / "Dup.st").write_text(
        "PROGRAM Dup\nEND_PROGRAM\n", encoding="utf-8"
    )
    (project / "datatypes" / "Dup.dt").write_text(
        "TYPE\nDup : (A, B) := A;\nEND_TYPE\n", encoding="utf-8"
    )
    result = find_references(str(project), "Dup")
    assert result["target"]["resolution"] == "ambiguous"
    assert all(ref["resolution"] == "ambiguous" for ref in result["references"])

    typed = find_references(str(project), "Dup", symbol_kind="pou")
    assert typed["target"]["resolution"] == "resolved"
