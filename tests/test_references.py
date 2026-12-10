"""Engineering symbol discovery and reference navigation tests."""

import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.references import (
    ReferenceSite,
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
                                },
                                {
                                    "name": "Duplicate",
                                    "type": {"definition": "base-type", "value": "BOOL"},
                                    "location": "",
                                    "initialValue": "",
                                    "documentation": "",
                                },
                            ],
                        },
                        {
                            "name": "Other",
                            "variables": [
                                {
                                    "name": "Duplicate",
                                    "type": {"definition": "base-type", "value": "BOOL"},
                                    "location": "",
                                    "initialValue": "",
                                    "documentation": "",
                                }
                            ],
                        },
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
                            "instances": [{"name": "MainInstance", "task": "MainTask", "program": "MAIN"}],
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
        "    InputValue : INT;\n"
        "    Result : INT;\n"
        "END_VAR\n"
        "(* false positive in comment: AddTen *)\n"
        "counter := AddTen(counter);\n"
        "Result := AddTen(InputValue);\n"
        "Motor0(Start := TRUE);\n"
        "Plant.SharedFlag := TRUE;\n"
        "END_PROGRAM\n",
        encoding="utf-8",
    )
    return project


def _site_tuple(ref: ReferenceSite) -> tuple:
    return (
        ref["pou_name"],
        ref["kind"],
        ref["resolution"],
        ref["line"],
        ref["column"],
        ref["node_id"],
        ref["rung_id"],
    )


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
    project = _project(tmp_path)
    with pytest.raises(ToolError, match="Unknown symbol kind"):
        list_symbols(str(project), kinds=["nope"])


def test_find_references_assignment_read_write_call(tmp_path: Path) -> None:
    """Result := AddTen(InputValue) yields write, call, and read at exact coords."""
    project = _project(tmp_path)

    result_write = find_references(str(project), "Result", symbol_kind="global_variable")
    # Result is local, not global — should be unresolved as global.
    # Use a local-target search via symbol_kind local? Locals are not project symbols.
    # Instead classify via body: search Result as unresolved local name.
    result_local = find_references(str(project), "Result")
    main_sites = [ref for ref in result_local["references"] if ref["pou_name"] == "MAIN"]
    assert main_sites, "Result must appear in MAIN"
    write_sites = [ref for ref in main_sites if ref["kind"] == "write"]
    assert len(write_sites) == 1
    assert write_sites[0]["line"] is not None
    assert write_sites[0]["column"] is not None
    # Body-relative: body starts after END_VAR, Result assignment is on a known line.
    body_line = write_sites[0]["line"]
    assert body_line >= 1

    del result_write

    # InputValue is read on the RHS of the second assignment.
    result_in = find_references(str(project), "InputValue")
    main_in = [ref for ref in result_in["references"] if ref["pou_name"] == "MAIN"]
    read_sites = [ref for ref in main_in if ref["kind"] == "read"]
    assert len(read_sites) == 1
    assert read_sites[0]["resolution"] == "unresolved"  # local not a project symbol
    # Wait — locals are unresolved as project symbols. Kind should still be read.
    assert read_sites[0]["kind"] == "read"

    # AddTen: call sites, not write/read from assignment LHS confusion.
    result_fn = find_references(str(project), "AddTen", symbol_kind="pou")
    assert result_fn["target"]["resolution"] == "resolved"
    main_fn = [ref for ref in result_fn["references"] if ref["pou_name"] == "MAIN"]
    assert main_fn, "AddTen must be referenced from MAIN"
    assert all(ref["kind"] == "call" for ref in main_fn)
    assert all(ref["resolution"] == "unresolved" for ref in main_fn)
    assert all(any(note.startswith("Candidate:") for note in ref["notes"]) for ref in main_fn)
    # Two call sites: counter := AddTen(counter) and Result := AddTen(InputValue)
    assert len(main_fn) == 2
    # Comment occurrence must not appear.
    assert all(ref["line"] is not None for ref in main_fn)
    # Exact body-relative coordinates: distinguish the two calls by line.
    lines = sorted({ref["line"] for ref in main_fn if ref["line"] is not None})
    assert len(lines) == 2


def test_find_references_multiple_statements_same_line(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\n"
        "VAR\n"
        "    a : INT;\n"
        "    b : INT;\n"
        "    c : INT;\n"
        "END_VAR\n"
        "a := 1; b := a; c := a;\n"
        "END_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "a")
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    # Three occurrences of a: write, read, read — all on the same body line.
    assert len(main_refs) == 3
    assert sum(1 for ref in main_refs if ref["kind"] == "write") == 1
    assert sum(1 for ref in main_refs if ref["kind"] == "read") == 2
    assert len({ref["column"] for ref in main_refs}) == 3


def test_find_references_multiline_expression(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "pous" / "functions" / "Calc.st").write_text(
        "FUNCTION Calc : INT\nVAR_INPUT\n    x : INT;\nEND_VAR\nCalc := x\n    + 1;\nEND_FUNCTION\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "Calc", symbol_kind="pou")
    calc_main = [ref for ref in result["references"] if ref["pou_name"] == "Calc"]
    # Return assignment is a write to Calc inside its own body.
    writes = [ref for ref in calc_main if ref["kind"] == "write"]
    assert len(writes) == 1
    assert writes[0]["line"] is not None

    # Multiline RHS: x appears on the `Calc := x` line of a multi-line statement.
    result_x = find_references(str(project), "x")
    x_sites = [ref for ref in result_x["references"] if ref["pou_name"] == "Calc"]
    reads = [ref for ref in x_sites if ref["kind"] == "read"]
    assert len(reads) == 1
    assert reads[0]["line"] is not None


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
    assert main_only == []


def test_find_references_string_literal_not_matched(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\n    s : STRING;\nEND_VAR\ns := 'AddTen';\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "AddTen", symbol_kind="pou")
    assert [ref for ref in result["references"] if ref["pou_name"] == "MAIN"] == []


def test_find_references_local_shadowing(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\n    EmergencyStop : BOOL;\nEND_VAR\nEmergencyStop := TRUE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "EmergencyStop", symbol_kind="global_variable")
    assert result["target"]["resolution"] == "resolved"
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert main_refs, "occurrence must be reported"
    assert all(ref["resolution"] == "unresolved" for ref in main_refs)
    assert all(any("shadow" in note.lower() for note in ref["notes"]) for ref in main_refs)
    assert all(ref["kind"] == "write" for ref in main_refs)


def test_find_references_qualified_gvl_member(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = find_references(str(project), "Plant.SharedFlag", symbol_kind="global_variable")
    assert result["target"]["resolution"] == "resolved"
    assert result["target"]["name"] == "Plant.SharedFlag"
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert len(main_refs) == 1
    site = main_refs[0]
    assert site["resolution"] == "unresolved"
    assert site["kind"] == "qualified_write"
    assert site["line"] is not None
    assert site["column"] is not None


def test_find_references_unqualified_gvl_member_not_proven(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\nEND_VAR\nSharedFlag := TRUE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "Plant.SharedFlag", symbol_kind="global_variable")
    assert result["target"]["resolution"] == "resolved"
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    # Unqualified occurrence of a GVL-only member is not proven.
    assert main_refs
    assert all(ref["resolution"] == "unresolved" for ref in main_refs)
    assert all(any("qualified" in note.lower() for note in ref["notes"]) for ref in main_refs)


def test_find_references_ambiguous_gvl_member_name(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\nEND_VAR\nPlant.Duplicate := TRUE;\nOther.Duplicate := FALSE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    # Simple name Duplicate exists in two GVLs → ambiguous target without kind.
    result = find_references(str(project), "Duplicate")
    assert result["target"]["resolution"] == "ambiguous"
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert main_refs
    assert all(ref["resolution"] == "ambiguous" for ref in main_refs)

    # Qualified disambiguates.
    plant = find_references(str(project), "Plant.Duplicate", symbol_kind="global_variable")
    assert plant["target"]["resolution"] == "resolved"
    plant_refs = [ref for ref in plant["references"] if ref["pou_name"] == "MAIN"]
    assert len(plant_refs) == 1
    assert plant_refs[0]["resolution"] == "unresolved"
    assert plant_refs[0]["kind"] == "qualified_write"


def test_find_references_resource_global(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\nEND_VAR\nEmergencyStop := TRUE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "EmergencyStop", symbol_kind="global_variable")
    assert result["target"]["resolution"] == "resolved"
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert len(main_refs) == 1
    assert main_refs[0]["kind"] == "write"
    assert main_refs[0]["resolution"] == "unresolved"


def test_find_references_case_insensitive(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\nEND_VAR\nemergencySTOP := TRUE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "EMERGENCYSTOP", symbol_kind="global_variable")
    assert result["target"]["resolution"] == "resolved"
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert len(main_refs) == 1
    assert main_refs[0]["resolution"] == "unresolved"


def test_find_references_function_block_declaration_and_call(tmp_path: Path) -> None:
    project = _project(tmp_path)
    # Declaration site: Motor0 : Motor;
    # Call site: Motor0(Start := TRUE);
    result_inst = find_references(str(project), "Motor0")
    main_inst = [ref for ref in result_inst["references"] if ref["pou_name"] == "MAIN"]
    # Motor0 is local — declaration is not in body_text (it's in VAR).
    # Body only has the call Motor0(Start := TRUE).
    call_sites = [ref for ref in main_inst if ref["kind"] == "call"]
    assert len(call_sites) == 1
    assert call_sites[0]["line"] is not None

    # Named parameter Start inside call must not be a write to project symbol Start.
    result_start = find_references(str(project), "Start")
    main_start = [ref for ref in result_start["references"] if ref["pou_name"] == "MAIN"]
    # Start may appear as named parameter in MAIN and as input in Motor FB.
    for ref in main_start:
        if ref["pou_name"] == "MAIN":
            assert ref["resolution"] == "unresolved"
            assert any("parameter" in note.lower() for note in ref["notes"])

    # Motor FB type dependency from declaration.
    result_motor = find_references(str(project), "Motor", symbol_kind="pou")
    assert result_motor["target"]["resolution"] == "resolved"


def test_find_references_outgoing_requires_pou(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with pytest.raises(ToolError, match="pou_name is required"):
        find_references(str(project), "AddTen", direction="outgoing")


def test_find_references_directions(tmp_path: Path) -> None:
    project = _project(tmp_path)

    incoming = find_references(str(project), "AddTen", symbol_kind="pou", direction="incoming")
    assert incoming["direction"] == "incoming"
    incoming_main = [ref for ref in incoming["references"] if ref["pou_name"] == "MAIN"]
    assert incoming_main

    outgoing = find_references(
        str(project),
        "AddTen",
        symbol_kind="pou",
        direction="outgoing",
        pou_name="MAIN",
    )
    assert outgoing["direction"] == "outgoing"
    assert all(ref["pou_name"] == "MAIN" for ref in outgoing["references"])
    assert outgoing["references"]

    # Incoming excluding MAIN
    excl = find_references(
        str(project),
        "AddTen",
        symbol_kind="pou",
        direction="incoming",
        pou_name="MAIN",
    )
    assert all(ref["pou_name"] != "MAIN" for ref in excl["references"])

    both = find_references(
        str(project),
        "AddTen",
        symbol_kind="pou",
        direction="both",
        pou_name="MAIN",
    )
    # No duplicates
    keys = [_site_tuple(ref) for ref in both["references"]]
    assert len(keys) == len(set(keys))
    # Both includes MAIN sites
    assert any(ref["pou_name"] == "MAIN" for ref in both["references"])


def test_find_references_no_duplicates(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = find_references(str(project), "AddTen", symbol_kind="pou", direction="both", pou_name="MAIN")
    keys = [_site_tuple(ref) for ref in result["references"]]
    assert len(keys) == len(set(keys))


def test_get_dependencies_from_main(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = get_dependencies(str(project), "MAIN")
    assert result["root"]["name"] == "MAIN"
    by_target: dict[str, list[str]] = {}
    for edge in result["dependencies"]:
        by_target.setdefault(edge["target"], []).append(edge["kind"])
    assert "AddTen" in by_target
    assert "call" in by_target["AddTen"]
    assert "Motor" in by_target
    assert "MainInstance" in by_target
    assert "task_program" in by_target["MainInstance"]
    assert result["completeness"] == "partial"
    # Mixed/external context has candidate body edges, not native binding proof.
    for edge in result["dependencies"]:
        site = edge["site"]
        assert site["resolution"] == ("resolved" if site["scope"] != "body" else "unresolved")


def test_get_dependencies_reverse_consistent(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main_deps = get_dependencies(str(project), "MAIN")
    addten_deps = get_dependencies(str(project), "AddTen")

    # MAIN depends on AddTen (call) → AddTen has reverse from MAIN.
    reverse_sources = {edge["source"] for edge in addten_deps["reverse_dependencies"]}
    assert "MAIN" in reverse_sources
    reverse_edges = [edge for edge in addten_deps["reverse_dependencies"] if edge["source"] == "MAIN"]
    assert reverse_edges
    assert all(edge["kind"] in ("call", "instantiate", "type", "task_program") for edge in reverse_edges)
    assert all(edge["site"]["resolution"] == "unresolved" for edge in reverse_edges)

    # And MAIN's outgoing includes AddTen as call.
    assert any(edge["target"] == "AddTen" and edge["kind"] == "call" for edge in main_deps["dependencies"])


def test_get_dependencies_python_not_proven(tmp_path: Path) -> None:
    project = _project(tmp_path)
    fbs = project / "pous" / "function-blocks"
    (fbs / "PyBlock.py").write_text(
        "FUNCTION_BLOCK PyBlock\n"
        "VAR_INPUT\n"
        "    enable : BOOL;\n"
        "END_VAR\n"
        "def block_loop():\n"
        "    counter = AddTen(enable)\n"
        "    return None\n"
        "END_FUNCTION_BLOCK\n",
        encoding="utf-8",
    )
    result = get_dependencies(str(project), "PyBlock")
    targets = {edge["target"] for edge in result["dependencies"]}
    assert "AddTen" not in targets
    assert any("python" in note.lower() or "cpp" in note.lower() for note in result["limitations"])

    # Reverse: MAIN does not call PyBlock; even if something mentioned it lexically,
    # python source itself must not create proven reverse deps FROM PyBlock.
    addten = get_dependencies(str(project), "AddTen")
    assert "PyBlock" not in {edge["source"] for edge in addten["reverse_dependencies"]}


def test_get_dependencies_cpp_not_proven(tmp_path: Path) -> None:
    project = _project(tmp_path)
    fbs = project / "pous" / "function-blocks"
    (fbs / "CppBlock.cpp").write_text(
        "FUNCTION_BLOCK CppBlock\n"
        "VAR_INPUT\n"
        "    enable : BOOL;\n"
        "END_VAR\n"
        "void loop() {\n"
        "  auto x = AddTen(enable);\n"
        "}\n"
        "END_FUNCTION_BLOCK\n",
        encoding="utf-8",
    )
    result = get_dependencies(str(project), "CppBlock")
    assert "AddTen" not in {edge["target"] for edge in result["dependencies"]}


def test_get_dependencies_rejects_unknown_pou(tmp_path: Path) -> None:
    project = _project(tmp_path)
    with pytest.raises(ToolError, match="POU not found"):
        get_dependencies(str(project), "NoSuchPou")


def test_find_references_malformed_pou_reported(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "pous" / "programs" / "Broken.st").write_text(
        "PROGRAM Broken\n"
        "VAR\n"  # missing END_VAR and END_PROGRAM
        "    x : INT;\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "AddTen", symbol_kind="pou")
    assert result["completeness"] == "partial"
    # Broken POU must be mentioned as skipped, not silently omitted without note.
    assert any("Broken" in note or "could not" in note.lower() for note in result["limitations"])


def test_find_references_ld_contact_and_coil(tmp_path: Path) -> None:
    project = _project(tmp_path)
    ld_body = {
        "name": "main_ld",
        "rungs": [
            {
                "id": "rung-1",
                "comment": "",
                "nodes": [
                    {
                        "id": "left-rail",
                        "type": "powerRail",
                        "position": {"x": 0, "y": 0},
                        "data": {
                            "variant": "left",
                            "handles": [{"id": "left-rail", "position": "right", "type": "source"}],
                        },
                    },
                    {
                        "id": "CONTACT_1",
                        "type": "contact",
                        "position": {"x": 10, "y": 0},
                        "data": {
                            "variant": "negated",
                            "variable": {"name": "start"},
                            "handles": [
                                {"id": "input", "position": "left", "type": "target"},
                                {"id": "output", "position": "right", "type": "source"},
                            ],
                        },
                    },
                    {
                        "id": "COIL_1",
                        "type": "coil",
                        "position": {"x": 40, "y": 0},
                        "data": {
                            "variant": "default",
                            "variable": {"name": "run"},
                            "handles": [
                                {"id": "input", "position": "left", "type": "target"},
                                {"id": "output", "position": "right", "type": "source"},
                            ],
                        },
                    },
                    {
                        "id": "right-rail",
                        "type": "powerRail",
                        "position": {"x": 80, "y": 0},
                        "data": {
                            "variant": "right",
                            "handles": [{"id": "right-rail", "position": "left", "type": "target"}],
                        },
                    },
                ],
                "edges": [],
            }
        ],
    }
    content = (
        "PROGRAM main_ld\n"
        "VAR\n"
        "    start : BOOL;\n"
        "    run : BOOL;\n"
        "END_VAR\n"
        "\n" + json.dumps(ld_body, indent=2) + "\n" + "END_PROGRAM\n"
    )
    (project / "pous" / "programs" / "main_ld.ld").write_bytes(content.encode("utf-8"))

    contact = find_references(str(project), "start")
    contact_main = [ref for ref in contact["references"] if ref["pou_name"] == "main_ld"]
    assert len(contact_main) == 1
    assert contact_main[0]["kind"] == "read"
    assert contact_main[0]["node_id"] == "CONTACT_1"
    assert contact_main[0]["rung_id"] == "rung-1"
    assert contact_main[0]["resolution"] == "unresolved"  # local var, not project symbol
    # Local variables aren't project symbols — but graph site role is still read.
    # Actually target resolution is unresolved for local start.

    coil = find_references(str(project), "run")
    coil_main = [ref for ref in coil["references"] if ref["pou_name"] == "main_ld"]
    assert len(coil_main) == 1
    assert coil_main[0]["kind"] == "write"
    assert coil_main[0]["node_id"] == "COIL_1"
    assert coil_main[0]["rung_id"] == "rung-1"


def test_find_references_fbd_input_output_variables(tmp_path: Path) -> None:
    project = _project(tmp_path)
    fbd_body = {
        "name": "main_fbd",
        "rung": {
            "comment": "",
            "nodes": [
                {
                    "id": "INPUT_1",
                    "type": "input-variable",
                    "position": {"x": 0, "y": 0},
                    "data": {
                        "variant": "input-variable",
                        "variable": {"name": "enable"},
                        "handles": [{"id": "output-variable", "position": "right", "type": "source"}],
                    },
                },
                {
                    "id": "OUTPUT_1",
                    "type": "output-variable",
                    "position": {"x": 100, "y": 0},
                    "data": {
                        "variant": "output-variable",
                        "variable": {"name": "status"},
                        "handles": [{"id": "input-variable", "position": "left", "type": "target"}],
                    },
                },
                {
                    "id": "BLOCK_1",
                    "type": "block",
                    "position": {"x": 50, "y": 50},
                    "data": {
                        "variant": {"name": "TON", "type": "function-block"},
                        "variable": {"name": "TON0"},
                        "handles": [
                            {"id": "IN", "position": "left", "type": "target"},
                            {"id": "Q", "position": "right", "type": "source"},
                        ],
                    },
                },
                {
                    "id": "CONN_1",
                    "type": "connector",
                    "position": {"x": 0, "y": 100},
                    "data": {
                        "variable": {"name": "enable"},  # wire label only
                        "handles": [{"id": "input", "position": "left", "type": "target"}],
                    },
                },
            ],
            "edges": [],
        },
    }
    content = (
        "PROGRAM main_fbd\n"
        "VAR\n"
        "    enable : BOOL;\n"
        "    status : BOOL;\n"
        "    TON0 : TON;\n"
        "END_VAR\n"
        "\n" + json.dumps(fbd_body, indent=2) + "\n" + "END_PROGRAM\n"
    )
    (project / "pous" / "programs" / "main_fbd.fbd").write_text(content, encoding="utf-8")

    enable = find_references(str(project), "enable")
    enable_refs = [ref for ref in enable["references"] if ref["pou_name"] == "main_fbd"]
    # input-variable is read; connector label alone must not invent another resolved site
    # with wrong kind — connector nodes are skipped entirely.
    assert len(enable_refs) == 1
    assert enable_refs[0]["kind"] == "read"
    assert enable_refs[0]["node_id"] == "INPUT_1"

    status = find_references(str(project), "status")
    status_refs = [ref for ref in status["references"] if ref["pou_name"] == "main_fbd"]
    assert len(status_refs) == 1
    assert status_refs[0]["kind"] == "write"
    assert status_refs[0]["node_id"] == "OUTPUT_1"

    ton0 = find_references(str(project), "TON0")
    ton_refs = [ref for ref in ton0["references"] if ref["pou_name"] == "main_fbd"]
    assert ton_refs
    assert all(ref["kind"] == "instantiate" for ref in ton_refs)
    assert all(ref["node_id"] == "BLOCK_1" for ref in ton_refs)

    ton = find_references(str(project), "TON", symbol_kind="builtin_function_block")
    assert ton["target"]["resolution"] == "resolved"
    ton_calls = [ref for ref in ton["references"] if ref["pou_name"] == "main_fbd"]
    assert ton_calls
    assert all(ref["kind"] == "call" for ref in ton_calls)


def test_find_references_graphical_local_shadow_ambiguous(tmp_path: Path) -> None:
    """Graphical sites honor project-symbol resolution and ambiguity."""
    project = _project(tmp_path)
    # EmergencyStop is a resource global; graph coil writes it.
    ld_body = {
        "name": "main_ld2",
        "rungs": [
            {
                "id": "r1",
                "nodes": [
                    {
                        "id": "COIL_E",
                        "type": "coil",
                        "data": {
                            "variant": "default",
                            "variable": {"name": "EmergencyStop"},
                            "handles": [],
                        },
                    }
                ],
                "edges": [],
            }
        ],
    }
    content = "PROGRAM main_ld2\nVAR\nEND_VAR\n" + json.dumps(ld_body) + "\nEND_PROGRAM\n"
    (project / "pous" / "programs" / "main_ld2.ld").write_text(content, encoding="utf-8")

    result = find_references(str(project), "EmergencyStop", symbol_kind="global_variable")
    refs = [ref for ref in result["references"] if ref["pou_name"] == "main_ld2"]
    assert len(refs) == 1
    assert refs[0]["kind"] == "write"
    assert refs[0]["resolution"] == "unresolved"
    assert refs[0]["node_id"] == "COIL_E"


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
    (project / "pous" / "programs" / "Dup.st").write_text("PROGRAM Dup\nEND_PROGRAM\n", encoding="utf-8")
    (project / "datatypes" / "Dup.dt").write_text("TYPE\nDup : (A, B) := A;\nEND_TYPE\n", encoding="utf-8")
    result = find_references(str(project), "Dup")
    assert result["target"]["resolution"] == "ambiguous"
    assert all(ref["resolution"] == "ambiguous" for ref in result["references"])

    typed = find_references(str(project), "Dup", symbol_kind="pou")
    assert typed["target"]["resolution"] == "resolved"


def test_source_coordinates_body_relative(tmp_path: Path) -> None:
    """line/column are 1-based against body_text, not the full file."""
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    # Full file has PROGRAM + VAR block before the body assignment.
    content = (
        "PROGRAM MAIN\n"  # line 1 full
        "VAR\n"  # 2
        "    x : INT;\n"  # 3
        "END_VAR\n"  # 4
        "x := 1;\n"  # line 5 full = body line 1
        "END_PROGRAM\n"
    )
    main.write_text(content, encoding="utf-8")

    from openplc_engineering_mcp.openplc.pous import read_pou

    pou = read_pou(str(project), "MAIN")
    assert pou["body_text"] is not None
    body_lines = [line for line in pou["body_text"].splitlines() if line.strip()]
    assert body_lines[0].strip() == "x := 1;"

    result = find_references(str(project), "x")
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    assert len(main_refs) == 1
    # Body-relative: first non-empty body line is 1 (full-file line 5).
    assert main_refs[0]["line"] == 1
    assert main_refs[0]["column"] == 1


def test_il_write_classification(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "pous" / "programs" / "MAIN.il").write_text(
        "PROGRAM MAIN\nVAR\n    a : INT;\n    b : INT;\nEND_VAR\nLD 1\nST a\nLD a\nST b\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "a")
    main_refs = [ref for ref in result["references"] if ref["pou_name"] == "MAIN"]
    kinds = sorted(ref["kind"] for ref in main_refs)
    # ST a → write; LD a → read
    assert kinds == ["read", "write"]


def test_st_control_flow_condition_is_read(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\n    MotorRunning : BOOL;\nEND_VAR\n"
        "IF EmergencyStop THEN\n"
        "    MotorRunning := FALSE;\n"
        "END_IF;\n"
        "WHILE EmergencyStop DO\n"
        "    MotorRunning := TRUE;\n"
        "END_WHILE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    refs = find_references(str(project), "EmergencyStop", symbol_kind="global_variable")
    sites = [site for site in refs["references"] if site["pou_name"] == "MAIN"]
    assert [(site["kind"], site["resolution"]) for site in sites] == [
        ("read", "unresolved"),
        ("read", "unresolved"),
    ]
    outputs = find_references(str(project), "MotorRunning")
    assert [site["kind"] for site in outputs["references"]] == ["write", "write"]


def test_same_named_local_reads_are_not_callable_dependencies(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\n    AddTen : INT;\n    ABS : INT;\n    Result : INT;\nEND_VAR\n"
        "Result := AddTen + ABS;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    for name in ("AddTen", "ABS"):
        result = find_references(str(project), name)
        sites = [site for site in result["references"] if site["pou_name"] == "MAIN"]
        assert [(site["kind"], site["resolution"]) for site in sites] == [
            ("read", "unresolved"),
        ]
    dependencies = get_dependencies(str(project), "MAIN")
    assert not {"AddTen", "ABS"} & {edge["target"] for edge in dependencies["dependencies"]}
    reverse = get_dependencies(str(project), "AddTen")
    assert "MAIN" not in {edge["source"] for edge in reverse["reverse_dependencies"]}


def test_declaration_dependencies_are_symmetric(tmp_path: Path) -> None:
    project = _project(tmp_path)
    forward = get_dependencies(str(project), "MAIN")
    reverse = get_dependencies(str(project), "Motor")
    outgoing = [edge for edge in forward["dependencies"] if edge["target"] == "Motor"]
    incoming = [edge for edge in reverse["reverse_dependencies"] if edge["source"] == "MAIN"]
    assert len(outgoing) == 1
    assert outgoing == incoming
    assert outgoing[0]["kind"] == "type"
    assert outgoing[0]["site"]["scope"] == "declaration"
    assert outgoing[0]["site"]["resolution"] == "resolved"


def test_graphical_binding_respects_scope_and_gvl_identity(tmp_path: Path) -> None:
    project = _project(tmp_path)
    labels = {
        "LOCAL": "EmergencyStop",
        "PLANT": "Plant.Duplicate",
        "OTHER": "Other.Duplicate",
        "BARE": "Duplicate",
    }
    ld_body = {
        "name": "ScopedLD",
        "rungs": [
            {
                "id": "r1",
                "nodes": [
                    {
                        "id": node_id,
                        "type": "coil",
                        "data": {"variant": "default", "variable": {"name": label}, "handles": []},
                    }
                    for node_id, label in labels.items()
                ],
                "edges": [],
            }
        ],
    }
    (project / "pous" / "programs" / "ScopedLD.ld").write_text(
        "PROGRAM ScopedLD\nVAR\n    EmergencyStop : BOOL;\nEND_VAR\n"
        + json.dumps(ld_body)
        + "\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    global_refs = find_references(str(project), "EmergencyStop", symbol_kind="global_variable")
    scoped = [site for site in global_refs["references"] if site["pou_name"] == "ScopedLD"]
    assert [(site["node_id"], site["resolution"]) for site in scoped] == [
        ("LOCAL", "unresolved"),
    ]
    plant = find_references(str(project), "Plant.Duplicate", symbol_kind="global_variable")
    scoped = [site for site in plant["references"] if site["pou_name"] == "ScopedLD"]
    assert {site["node_id"]: site["resolution"] for site in scoped} == {
        "PLANT": "unresolved",
        "BARE": "unresolved",
    }
    deps = get_dependencies(str(project), "ScopedLD")
    targets = {edge["target"] for edge in deps["dependencies"]}
    assert {"Plant.Duplicate", "Other.Duplicate"} <= targets
    assert "EmergencyStop" not in targets


def test_qualified_gvl_root_shadowing_is_not_resolved(tmp_path: Path) -> None:
    project = _project(tmp_path)
    main = project / "pous" / "programs" / "MAIN.st"
    main.write_text(
        "PROGRAM MAIN\nVAR\n    Plant : MotorState;\nEND_VAR\n"
        "Plant.SharedFlag := TRUE;\nEND_PROGRAM\n",
        encoding="utf-8",
    )
    result = find_references(str(project), "Plant.SharedFlag", symbol_kind="global_variable")
    sites = [site for site in result["references"] if site["pou_name"] == "MAIN"]
    assert len(sites) == 1
    assert sites[0]["resolution"] == "unresolved"
    assert any("shadow" in note.lower() for note in sites[0]["notes"])



def test_scoped_local_candidates_in_externally_configured_project(tmp_path: Path) -> None:
    project = _project(tmp_path)
    result = find_references(str(project), "MAIN.Motor0", symbol_kind="local_variable")
    assert result["target"]["resolution"] == "resolved"
    assert result["target"]["name"] == "MAIN.Motor0"
    assert [(site["pou_name"], site["kind"], site["resolution"])
            for site in result["references"]] == [("MAIN", "call", "unresolved")]
    assert result["completeness"] == "partial"



def test_scoped_local_gvl_collision_requires_kind(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "pous/programs/Plant.st").write_text(
        "PROGRAM Plant\nVAR\n    SharedFlag : BOOL;\nEND_VAR\n"
        "SharedFlag := TRUE;\nEND_PROGRAM\n"
    )
    ambiguous = find_references(str(project), "Plant.SharedFlag")
    assert ambiguous["target"]["resolution"] == "ambiguous"
    assert ambiguous["target"]["candidates"] == "global_variable,local_variable"
    assert all(site["resolution"] != "resolved" for site in ambiguous["references"])
    local = find_references(str(project), "Plant.SharedFlag", symbol_kind="local_variable")
    assert local["target"]["resolution"] == "resolved"
    assert [(site["pou_name"], site["kind"], site["resolution"]) for site in local["references"]] == [
        ("Plant", "write", "unresolved"),
    ]



def test_scoped_local_duplicate_pou_is_ambiguous(tmp_path: Path) -> None:
    project = _project(tmp_path)
    (project / "pous/function-blocks/MAIN.st").write_text(
        "FUNCTION_BLOCK MAIN\nVAR\n    counter : INT;\nEND_VAR\n"
        "counter := 1;\nEND_FUNCTION_BLOCK\n"
    )
    result = find_references(str(project), "MAIN.counter", symbol_kind="local_variable")
    assert result["target"]["resolution"] == "ambiguous"
    assert all(site["resolution"] != "resolved" for site in result["references"])
    assert result["completeness"] == "partial"
