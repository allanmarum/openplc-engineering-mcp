"""Native snapshot projection and reference evidence through the public functions."""

import json
import subprocess
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import native_bridge, native_project
from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.execution import get_execution_configuration
from openplc_engineering_mcp.openplc.io import get_io_configuration
from openplc_engineering_mcp.openplc.native_catalog import inspect_library_references
from openplc_engineering_mcp.openplc.native_project import capture_native_project, inspect_native_project
from openplc_engineering_mcp.openplc.overview import get_project_overview
from openplc_engineering_mcp.openplc.project import validate_project
from openplc_engineering_mcp.openplc.references import find_references, get_dependencies
from openplc_engineering_mcp.openplc.symbols import list_symbols
from openplc_engineering_mcp.openplc.variables import list_global_variables, list_variables


@pytest.fixture
def project(tmp_path: Path) -> Path:
    metadata = {
        "meta": {"name": "NativeProject", "type": "plc-project"},
        "data": {
            "pous": [], "dataTypes": [], "libraries": [], "globalVariableLists": [],
            "configuration": {"resource": {"tasks": [], "instances": [], "globalVariables": []}},
        },
    }
    (tmp_path / "project.json").write_text(json.dumps(metadata))
    (tmp_path / "pous/programs").mkdir(parents=True)
    (tmp_path / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    state : MotorState;\nEND_VAR\nstate := Off;\nEND_PROGRAM\n"
    )
    (tmp_path / "datatypes").mkdir()
    (tmp_path / "datatypes/MotorState.dt").write_text("TYPE\nMotorState : (Off, On);\nEND_TYPE\n")
    return tmp_path


def test_native_project_and_structural_reference_evidence(project: Path) -> None:
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    validated = validate_project(str(project), native_model=True)
    assert validated["valid"], validated["warnings"]
    assert validated["content_hash"] == validate_project(str(project))["content_hash"]
    summary = get_project_overview(str(project), native_model=True)
    assert summary["name"] == "NativeProject"
    assert summary["pous"]["programs"] == ["main"]
    assert summary["datatypes"] == ["MotorState"]
    evidence = find_references(str(project), "MotorState", symbol_kind="data_type", native_evidence=True)
    assert evidence["completeness"] == "partial"
    assert "native_evidence" in evidence
    native = evidence["native_evidence"]
    assert native["total_matches"] > 0
    assert native["type_references"] == [
        {"kind": "pou-variable", "container": "main", "variableName": "state"}
    ]
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_scoped_editor_impact_remains_candidate_evidence(project: Path) -> None:
    source = project / "pous/programs/main.st"
    source.write_text(source.read_text().replace("state := Off;", "state := Off; (* state *)"))
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    result = find_references(str(project), "main.state", native_evidence=True)
    assert "native_evidence" in result
    evidence = result["native_evidence"]
    assert evidence["search_query"] == "state"
    assert evidence["total_matches"] >= 3
    impact = evidence["variable_impact"]
    assert impact["status"] == "analyzed"
    assert impact["scope"] == "local"
    assert impact["owner"] == "main"
    assert impact["total_references"] == 2  # Editor text scan includes the comment
    assert any(site["kind"] == "write" and site["resolution"] == "resolved"
               for site in result["references"])
    assert result["completeness"] == "partial"
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_native_project_reuses_supplied_snapshot(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    snapshot = capture_native_project(str(project))
    source = project / "pous/programs/main.st"
    original = source.read_bytes()
    source.write_text(source.read_text().replace("state := Off", "state := On"))
    actual_invoke = native_project.invoke_native

    def restore_before_bridge(operation: object, payload: str, **fields: str) -> object:
        # A temporary intervening revision must not become the search input.
        assert "state := Off" in payload
        source.write_bytes(original)
        return actual_invoke(operation, payload, **fields)  # type: ignore[arg-type]

    monkeypatch.setattr(native_project, "invoke_native", restore_before_bridge)
    result = inspect_native_project(str(project), query="state", _snapshot=snapshot)
    assert result["snapshot_hash"] == snapshot.snapshot_hash


def test_editor_global_impact_respects_external_scope(project: Path) -> None:
    metadata = json.loads((project / "project.json").read_text())
    metadata["data"]["configuration"]["resource"]["globalVariables"] = [{
        "name": "Permit", "class": "global", "type": {"definition": "base-type", "value": "BOOL"},
        "location": "", "initialValue": "", "documentation": "",
    }]
    (project / "project.json").write_text(json.dumps(metadata))
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR_EXTERNAL\n Permit : BOOL;\nEND_VAR\nPermit := TRUE;\nEND_PROGRAM\n"
    )
    (project / "pous/programs/Other.st").write_text(
        "PROGRAM Other\nVAR\n Permit : BOOL;\nEND_VAR\nPermit := FALSE;\nEND_PROGRAM\n"
    )
    result = inspect_native_project(str(project), query="Permit", kind="global_variable")
    impact = result["evidence"]["variable_impact"]
    assert impact["status"] == "analyzed" and impact["scope"] == "global"
    assert {ref["pouName"] for ref in impact["references"]} == {"main"}
    unsupported = inspect_native_project(str(project), query="Plant.Ready", kind="global_variable")
    assert unsupported["evidence"]["variable_impact"]["status"] == "unsupported"


def test_native_project_model_projection_and_revision(project: Path) -> None:
    first = inspect_native_project(str(project), include_model=True)
    assert not first["warnings"]
    model = first["model"]
    assert model["pous"][0]["name"] == "main"
    assert model["pous"][0]["interface"]["variables"][0]["name"] == "state"
    assert model["dataTypes"][0]["name"] == "MotorState"
    assert model["inspection"]["datatypes"] == list_datatypes(str(project))
    assert model["inspection"]["pouInterfaces"] == [{
        "name": "main", "kind": "program", "language": "st",
        "variables": list_variables(str(project), "main"),
    }]
    assert model["resource"]["tasks"] == []
    assert model["resource"]["instances"] == []
    assert model["resource"]["globalVariables"] == []
    assert model["globalVariableLists"] == []
    assert model["libraries"] == []
    assert model["inspection"]["libraries"] == inspect_library_references(
        json.loads((project / "project.json").read_text())
    )
    assert model["servers"] == []
    assert model["remoteDevices"] == []
    assert isinstance(model["deviceConfiguration"], dict)
    assert model["devicePinMapping"] == {}
    assert first["root"] == str(project)
    assert first["content_hash"] == validate_project(str(project))["content_hash"]
    assert "model" not in inspect_native_project(str(project))
    assert first["snapshot_hash"] == capture_native_project(str(project)).snapshot_hash

    source = project / "pous/programs/main.st"
    source.write_text(source.read_text().replace("state := Off", "state := On"))
    second = inspect_native_project(str(project), include_model=True)
    assert second["content_hash"] == first["content_hash"]
    assert second["snapshot_hash"] != first["snapshot_hash"]
    assert "state := On" in second["model"]["pous"][0]["body"]["value"]


def test_native_snapshot_limits_metadata_before_parser(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native_project, "_LIMIT", 32)
    with pytest.raises(ToolError, match="snapshot exceeds the size limit"):
        capture_native_project(str(project))
    with pytest.raises(ToolError, match="snapshot exceeds the size limit"):
        validate_project(str(project), native_model=True)


def test_native_snapshot_rejects_change_during_bridge(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def changed(*args: object, **kwargs: object) -> dict[str, object]:
        (project / "pous/programs/new.st").write_text("PROGRAM new\nEND_PROGRAM\n")
        return {"warnings": [], "summary": {}}

    monkeypatch.setattr(native_project, "invoke_native", changed)
    with pytest.raises(ToolError, match="Project changed during native model inspection"):
        inspect_native_project(str(project))


@pytest.mark.parametrize("response", [
    {},
    {"warnings": [123]},
    {"warnings": []},
    {"warnings": [], "summary": {}, "model": {}},
])
def test_native_project_rejects_incomplete_bridge_response(
    project: Path, monkeypatch: pytest.MonkeyPatch, response: dict[str, object],
) -> None:
    monkeypatch.setattr(native_project, "invoke_native", lambda *args, **kwargs: response)
    with pytest.raises(ToolError, match="Invalid native|Incomplete native"):
        inspect_native_project(str(project), include_model=True)


def test_native_project_rejects_incomplete_summary(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native_project, "invoke_native", lambda *args, **kwargs: {
        "warnings": [], "summary": {"name": "NativeProject", "type": "plc-project"},
    })
    with pytest.raises(ToolError, match="Invalid native project summary collection"):
        inspect_native_project(str(project))


def test_native_project_warnings_discard_projections(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(native_project, "invoke_native", lambda *args, **kwargs: {
        "warnings": ["incomplete native model"], "summary": {}, "model": {}, "evidence": {},
    })
    result = inspect_native_project(str(project), include_model=True, query="state")
    assert result["warnings"] == ["incomplete native model"]
    assert not ({"summary", "model", "evidence"} & result.keys())


def test_native_project_rejects_duplicate_pous(project: Path) -> None:
    (project / "pous/programs/MAIN.st").write_text("PROGRAM MAIN\nEND_PROGRAM\n")
    with pytest.raises(ToolError, match="Duplicate POU identity"):
        get_project_overview(str(project), native_model=True)


def test_native_project_rejects_symlink(project: Path) -> None:
    (project / "pous/programs/alias.st").symlink_to(project / "pous/programs/main.st")
    with pytest.raises(ToolError, match="Symbolic link"):
        validate_project(str(project), native_model=True)


def test_native_project_rejects_silent_source_truncation(project: Path) -> None:
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    label : STRING;\nEND_VAR\nlabel := 'END_PROGRAM';\nEND_PROGRAM\n"
    )
    result = validate_project(str(project), native_model=True)
    assert not result["valid"]
    assert any("body differs" in warning for warning in result["warnings"])

def test_native_st_semantics(project: Path) -> None:
    (project / "pous/functions").mkdir()
    (project / "pous/functions/AddOne.st").write_text(
        "FUNCTION AddOne : INT\nVAR_INPUT\n    value : INT;\nEND_VAR\n"
        "AddOne := value + 1;\nEND_FUNCTION\n"
    )
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    count : INT;\nEND_VAR\ncount := AddOne(count);\nEND_PROGRAM\n"
    )
    result = find_references(str(project), "AddOne", native_evidence=True)
    assert "native_evidence" in result
    sites = [site for site in result["references"] if site["pou_name"] == "main"]
    assert [(site["kind"], site["resolution"], site["line"], site["column"]) for site in sites] == [
        ("call", "resolved", 1, 10),
    ]
    assert any(note.startswith("Confirmed:") for note in sites[0]["notes"])
    forward = get_dependencies(str(project), "main")
    reverse = get_dependencies(str(project), "AddOne")
    calls = [edge for edge in forward["dependencies"] if edge["target"] == "AddOne"]
    assert calls == [edge for edge in reverse["reverse_dependencies"] if edge["source"] == "main"]
    assert calls[0]["site"]["resolution"] == "resolved"
    semantic = result["native_evidence"]["semantic"]
    assert semantic["status"] == "analyzed", semantic
    calls = [ref for ref in semantic["references"] if ref["kind"] == "FunctionCallExpression"]
    assert calls == [{
        "kind": "FunctionCallExpression",
        "location": {"path": "pous/programs/main.st", "line": 5, "column": 10},
        "resolved_type": "INT", "name": "ADDONE",
    }]
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    count : INT;\nEND_VAR\ncount := ;\nEND_PROGRAM\n"
    )
    result = find_references(str(project), "AddOne", native_evidence=True)
    assert "native_evidence" in result
    semantic = result["native_evidence"]["semantic"]
    assert semantic["status"] == "analysis_errors"
    assert semantic["error_count"] > 0
    assert not semantic["references"]



def test_native_configuration_projection_parity(project: Path) -> None:
    metadata = json.loads((project / "project.json").read_text())
    resource = metadata["data"]["configuration"]["resource"]
    variable = {
        "name": "Start", "type": {"definition": "base-type", "value": "BOOL"},
        "location": "%IX0.0", "documentation": "Start signal", "initialValue": None,
    }
    resource["globalVariables"] = [variable]
    resource["tasks"] = [
        {"name": "Fast", "triggering": "Cyclic", "interval": "T#20ms", "priority": 0},
        {"name": "Edge", "triggering": "Interrupt", "interval": "T#50ms", "priority": 1},
    ]
    resource["instances"] = [{"name": "Main", "task": "Fast", "program": "main"}]
    metadata["data"]["globalVariableLists"] = [{
        "name": "Plant", "variables": [{**variable, "name": "Enabled", "location": ""}],
        "documentation": "Plant state",
    }]
    (project / "project.json").write_text(json.dumps(metadata))
    (project / "devices/servers").mkdir(parents=True)
    (project / "devices/remote").mkdir()
    (project / "devices/configuration.json").write_text(json.dumps({"deviceBoard": "Arduino Uno"}))
    (project / "devices/pin-mapping.json").write_text(json.dumps({
        "Arduino Uno": [{"pin": "2", "pinType": "digitalInput", "address": "%IX0.0", "alias": "Start"}],
        "Arduino Mega": [{"pin": "22", "pinType": "digitalOutput", "address": "%QX0.0"}],
    }))
    (project / "devices/servers/Local.json").write_text(json.dumps({
        "name": "Local", "protocol": "modbus-tcp",
    }))
    (project / "devices/remote/Drive.json").write_text(json.dumps({
        "name": "Drive", "protocol": "modbus-tcp",
        "modbusTcpConfig": {"timeout": 1000, "ioGroups": [{
            "id": "g1", "name": "Inputs", "functionCode": "3", "cycleTime": 100,
            "offset": "0", "length": 1, "errorHandling": "keep-last-value", "ioPoints": [{
                "id": "p1", "name": "Speed", "type": "WORD", "iecLocation": "%IW0", "alias": "ActualSpeed",
            }],
        }]},
    }))
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    model = inspect_native_project(str(project), include_model=True)
    assert not model["warnings"], model["warnings"]
    configuration = model["model"]["inspection"]["configuration"]
    assert configuration["execution"] == get_execution_configuration(str(project))
    assert configuration["globals"] == list_global_variables(str(project))
    assert configuration["io"] == get_io_configuration(str(project))
    assert configuration["execution"]["tasks"][1]["interval"] is None
    symbols = list_symbols(
        str(project), kinds=["communication_object", "global_variable_list", "global_variable"],
    )
    communication = [item for item in symbols["symbols"] if item["kind"] == "communication_object"]
    assert communication == sorted(configuration["communication"], key=lambda item: item["qualified_name"])
    assert communication[0]["detail"]["io_points"] == [{
        "id": "p1", "name": "Speed", "iecLocation": "%IW0", "alias": "ActualSpeed",
    }]
    assert any(item["qualified_name"] == "Plant.Enabled" for item in symbols["symbols"])
    assert get_project_overview(str(project)) == get_project_overview(str(project), native_model=True)
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_scoped_configuration_does_not_require_valid_pous_or_other_collections(project: Path) -> None:
    metadata = json.loads((project / "project.json").read_text())
    resource = metadata["data"]["configuration"]["resource"]
    resource["globalVariables"] = {"invalid": True}
    resource["tasks"] = [{"name": "Fast", "triggering": "Cyclic", "interval": "T#20ms", "priority": 0}]
    (project / "project.json").write_text(json.dumps(metadata))
    (project / "pous/programs/main.st").write_text("not a POU")
    assert get_execution_configuration(str(project))["tasks"][0]["name"] == "Fast"
    with pytest.raises(ToolError, match="global variables must be an array"):
        list_global_variables(str(project))
    assert get_io_configuration(str(project)) == {"device_board": "OpenPLC Simulator", "io_points": []}


def test_malformed_split_communication_does_not_fall_back_to_embedded(project: Path) -> None:
    metadata = json.loads((project / "project.json").read_text())
    metadata["data"]["servers"] = [{"name": "Old", "protocol": "modbus-tcp"}]
    (project / "project.json").write_text(json.dumps(metadata))
    (project / "devices/servers").mkdir(parents=True)
    (project / "devices/servers/Bad.json").write_text(json.dumps({"name": "Bad", "protocol": "invalid"}))
    with pytest.raises(ToolError, match=r"devices/servers/Bad\.json"):
        list_symbols(str(project), kinds=["communication_object"])


def test_native_model_rejects_legacy_pin_name(project: Path) -> None:
    (project / "devices").mkdir()
    (project / "devices/pin-mapping.json").write_text(json.dumps({
        "OpenPLC Simulator": [{"pin": "2", "pinType": "digitalInput", "address": "%IX0.0", "name": "Old"}],
    }))
    result = validate_project(str(project), native_model=True)
    assert not result["valid"]
    assert any("legacy pin name" in warning for warning in result["warnings"])


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_native_model_mcp_contract(project: Path) -> None:
    from mcp import Client

    from openplc_engineering_mcp.server import mcp

    async with Client(mcp, raise_exceptions=True) as client:
        overview = await client.call_tool(
            "get_project_overview", {"project_path": str(project), "native_model": True}
        )
        assert not overview.is_error
        assert overview.structured_content is not None
        assert overview.structured_content["pous"]["programs"] == ["main"]
        result = await client.call_tool(
            "find_references",
            {"project_path": str(project), "symbol_name": "MotorState",
             "symbol_kind": "data_type", "native_evidence": True},
        )
        assert not result.is_error
        assert result.structured_content is not None
        assert result.structured_content["native_evidence"]["type_references"]


def test_native_project_callable_signatures(project: Path) -> None:
    (project / "pous/functions").mkdir()
    (project / "pous/function-blocks").mkdir()
    (project / "pous/functions/AddOne.st").write_text(
        "FUNCTION AddOne : INT\nVAR_INPUT\n    value : INT;\nEND_VAR\n"
        "AddOne := value + 1;\nEND_FUNCTION\n"
    )
    (project / "pous/function-blocks/Drive.st").write_text(
        "FUNCTION_BLOCK Drive\nVAR_INPUT\n    start : BOOL;\nEND_VAR\n"
        "VAR_OUTPUT\n    running : BOOL;\nEND_VAR\nVAR\n    internalState : INT;\nEND_VAR\n"
        "running := start;\nEND_FUNCTION_BLOCK\n"
    )
    model = inspect_native_project(str(project), include_model=True)
    assert not model["warnings"], model["warnings"]
    signatures = {entry["name"]: entry for entry in model["model"]["inspection"]["pouSignatures"]}
    assert signatures["AddOne"] == {
        "name": "AddOne", "kind": "function", "return_type": "INT",
        "pins": [{"name": "value", "class": "input", "type": "INT"}],
    }
    assert signatures["Drive"] == {
        "name": "Drive", "kind": "function-block", "return_type": None,
        "pins": [
            {"name": "start", "class": "input", "type": "BOOL"},
            {"name": "running", "class": "output", "type": "BOOL"},
        ],
    }


def test_native_call_coordinates_and_error_fallback(project: Path) -> None:
    functions = project / "pous/functions"
    functions.mkdir()
    (functions / "AddOne.st").write_bytes(
        b"FUNCTION AddOne : INT\r\nVAR_INPUT\r\n    value : INT;\r\nEND_VAR\r\n"
        b"AddOne := value + 1;\r\nEND_FUNCTION\r\n"
    )
    path = project / "pous/programs/main.st"
    source = "PROGRAM main\r\nVAR\r\n    count : INT;\r\nEND_VAR\r\n\r\n"
    body = "(* \U0001f600 *) count := aDdOnE(count);"
    path.write_bytes((source + body + "\r\nEND_PROGRAM\r\n").encode("utf-8"))
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    result = find_references(str(project), "ADDONE")
    calls = [site for site in result["references"] if site["pou_name"] == "main"]
    assert len(calls) == 1
    assert (calls[0]["line"], calls[0]["column"]) == (1, body.index("aDdOnE") + 1)
    assert calls[0]["resolution"] == "resolved"
    assert result["completeness"] == "partial"
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # A compilation error elsewhere must not turn a lexical match into a binding.
    path.write_bytes((source + body + "\r\ncount := ;\r\nEND_PROGRAM\r\n").encode("utf-8"))
    result = find_references(str(project), "AddOne")
    calls = [site for site in result["references"] if site["pou_name"] == "main"]
    assert len(calls) == 1
    assert calls[0]["resolution"] == "unresolved"
    assert any(note.startswith("Candidate:") for note in calls[0]["notes"])
    assert result["completeness"] == "partial"



def test_native_fb_instance_and_scoped_variable_binding(project: Path) -> None:
    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    (blocks / "DriveBlock.st").write_text(
        "FUNCTION_BLOCK DriveBlock\nVAR_INPUT\n    Enable : BOOL;\nEND_VAR\n"
        "VAR_OUTPUT\n    Running : BOOL;\nEND_VAR\nRunning := Enable;\nEND_FUNCTION_BLOCK\n"
    )
    main = project / "pous/programs/main.st"
    main.write_text(
        "PROGRAM main\nVAR\n    drive : DriveBlock;\n    count : INT;\n    ready : BOOL;\nEND_VAR\n"
        "count := count + 1;\nIF ready THEN\n"
        "    dRiVe(Enable := ready, Running => ready);\nEND_IF;\nEND_PROGRAM\n"
    )
    (project / "pous/programs/Other.st").write_text(
        "PROGRAM Other\nVAR\n    count : INT;\nEND_VAR\ncount := count + 2;\nEND_PROGRAM\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    fb = find_references(str(project), "driveblock", symbol_kind="pou")
    assert fb["target"]["resolution"] == "resolved"
    assert [(s["pou_name"], s["kind"], s["resolution"], s["line"], s["column"])
            for s in fb["references"]] == [("main", "call", "resolved", 3, 5)], fb
    assert "instance token" in fb["references"][0]["notes"][1]
    instance = find_references(str(project), "MAIN.DRIVE")
    assert instance["target"]["kind"] == "local_variable"
    assert [(s["kind"], s["resolution"], s["line"], s["column"])
            for s in instance["references"]] == [("call", "resolved", 3, 5)], instance
    local = find_references(str(project), "main.count")
    assert local["target"]["name"] == "main.count"
    assert [(s["pou_name"], s["kind"], s["resolution"], s["line"], s["column"])
            for s in local["references"]] == [
        ("main", "write", "resolved", 1, 1), ("main", "read", "resolved", 1, 10),
    ], local
    assert not find_references(
        str(project), "main.count", direction="outgoing", pou_name="Other",
    )["references"]
    ready = find_references(str(project), "main.ready")
    assert [(s["kind"], s["resolution"]) for s in ready["references"]] == [
        ("read", "resolved"), ("read", "resolved"), ("write", "resolved"),
    ], ready
    forward = get_dependencies(str(project), "main")
    reverse = get_dependencies(str(project), "DriveBlock")
    calls = [e for e in forward["dependencies"] if e["target"] == "DriveBlock" and e["kind"] == "call"]
    assert calls == [
        e for e in reverse["reverse_dependencies"] if e["source"] == "main" and e["kind"] == "call"
    ]
    assert calls[0]["site"] == fb["references"][0]
    assert any(e["target"] == "DriveBlock" and e["kind"] == "type" for e in forward["dependencies"])
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # A compilation error in the same project suppresses native binding proof.
    main.write_text(main.read_text().replace("count := count + 1;", "count := ;"))
    broken = find_references(str(project), "main.drive")
    assert broken["references"] and all(s["resolution"] == "unresolved" for s in broken["references"])
    assert broken["completeness"] == "partial"
    assert not find_references(str(project), "DriveBlock")["references"]



def test_native_fb_binding_is_scoped_to_owning_declaration(project: Path) -> None:
    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    (blocks / "Worker.st").write_text("FUNCTION_BLOCK Worker\nEND_FUNCTION_BLOCK\n")
    (blocks / "Controller.st").write_text(
        "FUNCTION_BLOCK Controller\nVAR\n    driveUnit : Worker;\nEND_VAR\n"
        "driveUnit();\nEND_FUNCTION_BLOCK\n"
    )
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    driveUnit : INT;\nEND_VAR\n"
        "driveUnit := driveUnit + 1;\nEND_PROGRAM\n"
    )
    result = find_references(str(project), "Worker")
    assert [(s["pou_name"], s["kind"], s["resolution"]) for s in result["references"]] == [
        ("Controller", "call", "resolved"),
    ], result
    assert [(s["kind"], s["resolution"]) for s in
            find_references(str(project), "Controller.driveUnit")["references"]] == [("call", "resolved")]
    assert [(s["kind"], s["resolution"]) for s in
            find_references(str(project), "main.driveUnit")["references"]] == [
        ("write", "resolved"), ("read", "resolved"),
    ]



def test_native_formal_parameter_directions(project: Path) -> None:
    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    (blocks / "Adjuster.st").write_text(
        "FUNCTION_BLOCK Adjuster\nVAR_INPUT\n    amount : INT;\nEND_VAR\n"
        "VAR_IN_OUT\n    position : INT;\nEND_VAR\n"
        "VAR_OUTPUT\n    outputValue : INT;\nEND_VAR\n"
        "position := position + amount;\noutputValue := position;\nEND_FUNCTION_BLOCK\n"
    )
    functions = project / "pous/functions"
    functions.mkdir()
    (functions / "Increment.st").write_text(
        "FUNCTION Increment : INT\nVAR_INPUT\n    value : INT;\nEND_VAR\n"
        "Increment := value + 1;\nEND_FUNCTION\n"
    )
    main = project / "pous/programs/main.st"
    main.write_text(
        "PROGRAM main\nVAR\n    adjust : Adjuster;\n    delta : INT;\n"
        "    targetPos : INT;\n    resultValue : INT;\nEND_VAR\n"
        "adjust(delta, position := targetPos, outputValue => resultValue);\n"
        "resultValue := Increment(delta);\n"
        "resultValue := Increment(value := delta);\nEND_PROGRAM\n"
    )
    actual = find_references(str(project), "main.delta")
    assert [(site["kind"], site["resolution"], site["line"], site["column"])
            for site in actual["references"]] == [
        ("read", "resolved", 1, 8), ("read", "resolved", 2, 26), ("read", "resolved", 3, 35),
    ], actual
    inout = find_references(str(project), "main.targetPos")
    assert [(site["kind"], site["resolution"], site["line"], site["column"])
            for site in inout["references"]] == [
        ("read", "resolved", 1, 27), ("write", "resolved", 1, 27),
    ], inout
    assert all(any("VAR_IN_OUT" in note for note in site["notes"]) for site in inout["references"])
    output = find_references(str(project), "main.resultValue")
    assert [(site["kind"], site["resolution"]) for site in output["references"]] == [
        ("write", "resolved"), ("write", "resolved"), ("write", "resolved"),
    ], output
    # Query the callee's declaration from the caller: positional associations
    # are anchored on the call token and named ones on the actual formal label.
    def caller_sites(name: str) -> list[tuple[str, str, int | None, int | None]]:
        refs = find_references(str(project), name, direction="outgoing", pou_name="main")
        assert refs["target"]["resolution"] == "resolved", refs
        return [(site["kind"], site["resolution"], site["line"], site["column"])
                for site in refs["references"]]

    assert caller_sites("Adjuster.amount") == [("qualified_write", "resolved", 1, 1)]
    assert caller_sites("Adjuster.position") == [
        ("qualified_read", "resolved", 1, 15), ("qualified_write", "resolved", 1, 15),
    ]
    assert caller_sites("Adjuster.outputValue") == [("qualified_read", "resolved", 1, 38)]
    assert caller_sites("Increment.value") == [
        ("qualified_write", "resolved", 2, 16), ("qualified_write", "resolved", 3, 26),
    ]
    all_refs = find_references(str(project), "Increment.value")["references"]
    assert {site["pou_name"] for site in all_refs} == {"Increment", "main"}
    # The formal label is not an actual argument referring to a local.
    main.write_text(main.read_text().replace("delta : INT;", "delta : INT;\n    value : INT;"))
    labels = find_references(str(project), "main.value")
    assert labels["references"] and all(site["resolution"] == "unresolved" for site in labels["references"])
    main.write_text(main.read_text().replace("position := targetPos", "missing := targetPos"))
    assert all(site["resolution"] != "resolved"
               for site in find_references(str(project), "main.targetPos")["references"])



def test_native_configuration_global_and_gvl_bindings(project: Path) -> None:
    metadata = json.loads((project / "project.json").read_text())
    resource = metadata["data"]["configuration"]["resource"]

    def variable(name: str) -> dict:
        return {
            "name": name, "class": "global", "type": {"definition": "base-type", "value": "BOOL"},
            "location": "", "initialValue": "", "documentation": "",
        }

    resource["globalVariables"] = [variable("Permit")]
    resource["tasks"] = [{"name": "Cycle", "triggering": "Cyclic", "interval": "T#20ms", "priority": 0}]
    resource["instances"] = [{"name": "MainInstance", "task": "Cycle", "program": "main"}]
    metadata["data"]["globalVariableLists"] = [{"name": "Plant", "variables": [variable("Ready")]}]
    (project / "project.json").write_text(json.dumps(metadata))
    main = project / "pous/programs/main.st"
    main.write_bytes(
        b"PROGRAM main\r\nVAR_EXTERNAL\r\n    Permit : BOOL;\r\nEND_VAR\r\n"
        b"Permit := Plant.Ready;\r\npLaNt.rEaDy := Permit;\r\nEND_PROGRAM\r\n"
    )
    (project / "pous/programs/Other.st").write_text(
        "PROGRAM Other\nVAR\n    Permit : BOOL;\nEND_VAR\nPermit := TRUE;\nEND_PROGRAM\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    global_ref = find_references(str(project), "Permit", symbol_kind="global_variable")
    sites = [s for s in global_ref["references"] if s["pou_name"] == "main"]
    assert [(s["kind"], s["resolution"], s["line"], s["column"]) for s in sites] == [
        ("write", "resolved", 1, 1), ("read", "resolved", 2, 16),
    ], global_ref
    assert all(s["resolution"] != "resolved" for s in global_ref["references"] if s["pou_name"] == "Other")
    member = find_references(str(project), "Plant.Ready")
    assert [(s["kind"], s["resolution"], s["line"], s["column"]) for s in member["references"]] == [
        ("qualified_read", "resolved", 1, 11), ("qualified_write", "resolved", 2, 1),
    ], member
    deps = get_dependencies(str(project), "main")
    for result, name in [(global_ref, "Permit"), (member, "Plant.Ready")]:
        expected = [s for s in result["references"] if s["pou_name"] == "main"]
        assert [e["site"] for e in deps["dependencies"] if e["target"] == name] == sorted(
            expected, key=lambda s: (s["kind"], s["line"] or 0),
        )
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # Noncontiguous access remains unqualified, without invalidating unrelated proof.
    main.write_bytes(main.read_bytes().replace(b"pLaNt.rEaDy", b"Plant . Ready"))
    assert any(s["resolution"] == "resolved"
               for s in find_references(str(project), "Permit")["references"])

    # A mismatched external must not be accepted just because its name matches.
    main.write_bytes(main.read_bytes().replace(b"Permit : BOOL", b"Permit : INT"))
    assert all(s["resolution"] != "resolved" for s in find_references(str(project), "Permit")["references"])



def test_native_datatype_declaration_binding(project: Path) -> None:
    main = project / "pous/programs/main.st"
    main.write_text(
        "PROGRAM main\nVAR\n    state : MotorState;\n"
        "    history : ARRAY[0..1] OF MotorState;\nEND_VAR\n"
        "state := Off;\nEND_PROGRAM\n"
    )
    functions = project / "pous/functions"
    functions.mkdir()
    (functions / "SelectState.st").write_text(
        "FUNCTION SelectState : MotorState\nSelectState := Off;\nEND_FUNCTION\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    result = find_references(str(project), "motorstate", symbol_kind="data_type")
    confirmed = [s for s in result["references"] if s["resolution"] == "resolved"]
    assert [(s["pou_name"], s["kind"], s["scope"], s["line"], s["column"])
            for s in confirmed] == [
        ("main", "type", "declaration", None, None),
        ("SelectState", "type", "declaration", None, None),
    ], result
    for name in ("main", "SelectState"):
        deps = get_dependencies(str(project), name)
        sites = [e["site"] for e in deps["dependencies"] if e["target"] == "MotorState"]
        assert sites == [s for s in confirmed if s["pou_name"] == name], deps
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # A same-name reference in an invalid source set is not compiler proof.
    main.write_text(main.read_text().replace("state := Off;", "state := ;"))
    incomplete = find_references(str(project), "MotorState", symbol_kind="data_type")
    assert incomplete["completeness"] == "partial"
    assert not any(s["resolution"] == "resolved" for s in incomplete["references"])


def test_native_datatype_rejects_mismatched_target(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(native_project, "invoke_native", lambda *args, **kwargs: {
        "status": "analyzed", "reason": "probe", "bindings": [],
        "typeBindings": [{"path": "pous/programs/main.st",
                          "target": {"name": "Wrong", "path": "datatypes/MotorState.dt"}}],
    })
    evidence = native_project.inspect_native_call_sites(str(project))
    assert evidence.snapshot is None
    assert not evidence.types
    assert evidence.status.startswith("incomplete")



def test_native_selected_library_function_and_fb(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Produce a real .stlib using the exact pinned compiler. This is a
    # semantic-only probe: no generated C++ is built, linked or executed.
    root, node = native_bridge._configuration()
    compiled = subprocess.run(
        [node, "--input-type=module", "-e", """
            import { compileStlib } from 'strucpp';
            const result = compileStlib([
              {fileName: 'McpProbeAdd.st', source:
                'FUNCTION McpProbeAdd : INT\\nVAR_INPUT\\nvalue : INT;\\nEND_VAR\\n' +
                'McpProbeAdd := value + 1;\\nEND_FUNCTION\\n'},
              {fileName: 'McpProbeDrive.st', source:
                'FUNCTION_BLOCK McpProbeDrive\\nVAR_INPUT\\nEnable : BOOL;\\nEND_VAR\\n' +
                'VAR_OUTPUT\\nRunning : BOOL;\\nEND_VAR\\n' +
                'METHOD ReadBase : INT\\nVAR_INPUT increment : INT; END_VAR\\n' +
                'ReadBase := increment; END_METHOD\\n' +
                'METHOD ReadValue : INT\\nVAR_INPUT increment : INT; END_VAR\\n' +
                'ReadValue := increment; END_METHOD\\n' +
                'Running := Enable;\\nEND_FUNCTION_BLOCK\\n'},
              {fileName: 'McpProbeDerived.st', source:
                'FUNCTION_BLOCK McpProbeDerived EXTENDS McpProbeDrive\\n' +
                'METHOD OVERRIDE ReadValue : INT\\nVAR_INPUT increment : INT; END_VAR\\n' +
                'ReadValue := increment + 1; END_METHOD\\nEND_FUNCTION_BLOCK\\n'},
            ], {name: 'mcp-semantic-probe', version: '1.0.0', namespace: 'mcp_probe'});
            process.stdout.write(JSON.stringify(result));
        """],
        cwd=root, env=native_bridge._environment(), capture_output=True,
        encoding="utf-8", timeout=30, check=True,
    )
    result = json.loads(compiled.stdout)
    assert result["success"], result.get("errors")
    archive = result["archive"]
    assert archive["chunks"]
    pool = project.parent / "semantic-library-pool"
    pool.mkdir()
    file = pool / "probe.stlib"
    file.write_text(json.dumps(archive))
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(pool))
    metadata = json.loads((project / "project.json").read_text())
    metadata["data"]["libraries"] = [{"name": "mcp-semantic-probe", "version": "1.0.0"}]
    (project / "project.json").write_text(json.dumps(metadata))
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    drive : McpProbeDrive;\n    delta : INT;\n"
        "    resultValue : INT;\n    ready : BOOL;\nEND_VAR\n"
        "resultValue := McpProbeAdd(delta);\n"
        "drive(Enable := ready, Running => ready);\nEND_PROGRAM\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    for name, kind, line, column in (
        ("McpProbeAdd", "library_function", 1, 16),
        ("McpProbeDrive", "library_function_block", 2, 1),
    ):
        qualified = f"mcp-semantic-probe::{name}"
        result = find_references(str(project), qualified, symbol_kind=kind)
        assert result["target"]["resolution"] == "resolved", result
        assert [(site["kind"], site["resolution"], site["line"], site["column"])
                for site in result["references"]] == [("call", "resolved", line, column)], result
        deps = get_dependencies(str(project), "main")
        assert [e["site"] for e in deps["dependencies"]
                if e["target"].casefold() == qualified.casefold()] == result["references"]
    local = find_references(str(project), "main.delta")
    assert [(s["kind"], s["resolution"]) for s in local["references"]] == [("read", "resolved")], local
    local_fb = find_references(str(project), "main.drive")
    assert [(s["kind"], s["resolution"]) for s in local_fb["references"]] == [("call", "resolved")], local_fb
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # The selected archive's concrete FB identity also qualifies native
    # FBD calls. Generate the placed block with the pinned Editor builder.
    probe = Path(__file__).with_name("native_graph_binding_probe.cjs")
    graph = subprocess.run(
        [node, str(probe), str(root), "fbd", "function-block", "McpProbeDrive"],
        cwd=root, env=native_bridge._environment(), capture_output=True,
        encoding="utf-8", timeout=30, check=True,
    )
    graph_path = project / "pous/programs/GraphCaller.fbd"
    graph_path.write_text(graph.stdout)
    graph_refs = find_references(
        str(project), "mcp-semantic-probe::McpProbeDrive",
        direction="outgoing", pou_name="GraphCaller",
    )
    assert [(s["kind"], s["resolution"], s["node_id"]) for s in graph_refs["references"]] == [
        ("call", "resolved", "block"),
    ], graph_refs
    graph_instance = find_references(str(project), "GraphCaller.blockUnit")
    assert [(s["kind"], s["resolution"], s["node_id"]) for s in graph_instance["references"]] == [
        ("instantiate", "resolved", "block"),
    ], graph_instance
    graph_deps = get_dependencies(str(project), "GraphCaller")
    assert [edge["site"] for edge in graph_deps["dependencies"]
            if edge["target"].casefold() == "mcp-semantic-probe::mcpprobedrive"] == graph_refs["references"]
    graph_path.unlink()

    # The inherited inputs/outputs must be bound through the pinned
    # compiler's complete, verified archive lineage.
    main = project / "pous/programs/main.st"
    main.write_text(
        "PROGRAM main\nVAR\n    derived : McpProbeDerived;\n"
        "    ready : BOOL;\n    runningFlag : BOOL;\nEND_VAR\n"
        "derived(Enable := ready, Running => runningFlag);\nEND_PROGRAM\n"
    )
    inherited = find_references(str(project), "mcp-semantic-probe::McpProbeDerived")
    assert inherited["target"]["resolution"] == "resolved", inherited
    assert [(site["kind"], site["resolution"], site["line"], site["column"])
            for site in inherited["references"]] == [("call", "resolved", 1, 1)], inherited
    for target, role in (("main.ready", "read"), ("main.runningFlag", "write")):
        actual = find_references(str(project), target)
        assert [(site["kind"], site["resolution"]) for site in actual["references"]] == [
            (role, "resolved"),
        ], actual
    deps = get_dependencies(str(project), "main")
    assert [edge["site"] for edge in deps["dependencies"]
            if edge["target"].casefold() == "mcp-semantic-probe::mcpprobederived"] == inherited["references"]
    main.write_text(
        "PROGRAM main\nVAR\n    derived : McpProbeDerived;\n    delta : INT;\n"
        "    resultValue : INT;\n    units : ARRAY[0..1] OF McpProbeDerived;\nEND_VAR\n"
        "resultValue := derived.ReadBase(delta);\n"
        "resultValue := derived.ReadValue(increment := delta);\n"
        "resultValue := units[0].ReadBase(delta);\nEND_PROGRAM\n"
    )
    before_oop = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    for name, expected in (
        ("McpProbeDrive.ReadBase", [(1, 16), (3, 16)]),
        ("McpProbeDerived.ReadValue", [(2, 16)]),
        ("McpProbeDrive.ReadValue", []),
    ):
        qualified = f"mcp-semantic-probe::{name}"
        refs = find_references(str(project), qualified, symbol_kind="library_method")
        assert refs["target"]["resolution"] == "resolved", refs
        assert [(site["line"], site["column"]) for site in refs["references"]] == expected, refs
        assert all(site["resolution"] == "resolved" and site["kind"] == "call"
                   for site in refs["references"]), refs
        deps = get_dependencies(str(project), "main")
        assert [e["site"] for e in deps["dependencies"]
                if e["target"].casefold() == qualified.casefold()] == refs["references"]
    actual = find_references(str(project), "main.delta")
    assert [(site["kind"], site["resolution"]) for site in actual["references"]] == [
        ("read", "resolved"), ("read", "resolved"), ("read", "resolved"),
    ], actual
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before_oop

    # An unverified or nonexistent method must not yield a confirmed site.
    missing = find_references(str(project), "mcp-semantic-probe::McpProbeDerived.Missing")
    assert missing["target"]["resolution"] != "resolved"
    assert not any(site["resolution"] == "resolved" for site in missing["references"])
    main.write_bytes(before[main])

    # A unique exact version is not sufficient with a second installed
    # version under the same name; neither archive can become binding proof.
    archive["manifest"]["version"] = "2.0.0"
    (pool / "duplicate.stlib").write_text(json.dumps(archive))
    ambiguous = find_references(str(project), "mcp-semantic-probe::McpProbeAdd")
    assert ambiguous["target"]["resolution"] != "resolved"
    assert not any(s["resolution"] == "resolved" for s in ambiguous["references"])
    (pool / "duplicate.stlib").unlink()
    metadata["data"]["libraries"][0]["version"] = "9.0.0"
    (project / "project.json").write_text(json.dumps(metadata))
    wrong_version = find_references(str(project), "mcp-semantic-probe::McpProbeAdd")
    assert wrong_version["target"]["resolution"] != "resolved"

    # Distinct active archives exporting the same function/FB are not unique
    # bindings, even if the native registration chooses a first definition.
    other = json.loads(file.read_text())
    other["manifest"]["name"] = "mcp-semantic-other"
    other["manifest"]["namespace"] = "mcp_other"
    (pool / "other.stlib").write_text(json.dumps(other))
    metadata["data"]["libraries"] = [
        {"name": "mcp-semantic-probe", "version": "1.0.0"},
        {"name": "mcp-semantic-other", "version": "1.0.0"},
    ]
    (project / "project.json").write_text(json.dumps(metadata))
    collision = find_references(str(project), "mcp-semantic-probe::McpProbeAdd")
    assert collision["target"]["resolution"] != "resolved"
    assert not any(site["resolution"] == "resolved" for site in collision["references"])
    (pool / "other.stlib").unlink()
    metadata["data"]["libraries"] = [{"name": "mcp-semantic-probe", "version": "1.0.0"}]
    (project / "project.json").write_text(json.dumps(metadata))
    real_invoke = native_project.invoke_native

    def changed(*args, **kwargs):
        response = real_invoke(*args, **kwargs)
        if args[0] == "call_bindings":
            file.write_text(file.read_text() + "\n")
        return response

    monkeypatch.setattr(native_project, "invoke_native", changed)
    changed_pool = native_project.inspect_native_call_sites(str(project))
    assert changed_pool.snapshot is None
    assert not changed_pool.libraries
    assert changed_pool.status.startswith("incomplete")



def test_native_array_fb_instance_and_aggregate_access(project: Path) -> None:
    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    (blocks / "DriveBlock.st").write_text(
        "FUNCTION_BLOCK DriveBlock\nVAR_INPUT\n    Enable : BOOL;\nEND_VAR\n"
        "VAR_OUTPUT\n    Running : BOOL;\nEND_VAR\n"
        "Running := Enable;\nEND_FUNCTION_BLOCK\n"
    )
    (project / "datatypes/SampleData.dt").write_text(
        "TYPE\nSampleData : STRUCT\n    reading : INT;\nEND_STRUCT;\nEND_TYPE\n"
    )
    (project / "datatypes/SampleArray.dt").write_text(
        "TYPE\nSampleArray : ARRAY [0..1] OF SampleData;\nEND_TYPE\n"
    )
    main = project / "pous/programs/main.st"
    main.write_text(
        "PROGRAM main\nVAR\n    drives : ARRAY[0..1] OF DriveBlock;\n"
        "    samples : SampleArray;\n    sample : SampleData;\n"
        "    idx : INT;\n    delta : INT;\n    ready : BOOL;\n"
        "    runFlag : BOOL;\nEND_VAR\n"
        "drives[idx](Enable := ready, Running => runFlag);\n"
        "samples[idx].reading := delta;\n"
        "delta := samples[idx].reading;\n"
        "sample.reading := delta;\n"
        "delta := sample.reading;\nEND_PROGRAM\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    def sites(name: str) -> list[tuple[str, str, int | None, int | None]]:
        result = find_references(str(project), name)
        return [(s["kind"], s["resolution"], s["line"], s["column"]) for s in result["references"]]

    assert sites("DriveBlock") == [("call", "resolved", 1, 1)]
    assert sites("main.drives") == [("call", "resolved", 1, 1)]
    assert sites("main.idx") == [
        ("read", "resolved", 1, 8), ("read", "resolved", 2, 9), ("read", "resolved", 3, 18),
    ]
    assert sites("main.ready") == [("read", "resolved", 1, 23)]
    assert sites("main.runFlag") == [("write", "resolved", 1, 41)]
    assert sites("main.samples") == [("write", "resolved", 2, 1), ("read", "resolved", 3, 10)]
    assert sites("main.sample") == [("write", "resolved", 4, 1), ("read", "resolved", 5, 10)]
    assert sites("SampleData.reading") == [
        ("qualified_write", "resolved", 2, 1), ("qualified_read", "resolved", 3, 10),
        ("qualified_write", "resolved", 4, 1), ("qualified_read", "resolved", 5, 10),
    ]
    typed = find_references(str(project), "sampledata.READING", symbol_kind="data_type_member")
    assert typed["target"]["name"] == "SampleData.reading"
    assert typed["target"]["resolution"] == "resolved"
    assert all(any("access-path root" in note for note in site["notes"]) for site in typed["references"])
    calls = find_references(str(project), "DriveBlock")["references"]
    deps = get_dependencies(str(project), "main")
    assert [edge["site"] for edge in deps["dependencies"]
            if edge["target"] == "DriveBlock" and edge["kind"] == "call"] == calls
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    main.write_text(main.read_text().replace("drives[idx]", "drives[2]"))
    assert not any(s["resolution"] == "resolved" and s["kind"] == "call"
                   for s in find_references(str(project), "DriveBlock")["references"])



def test_native_fb_member_identity_is_not_the_root_identity(project: Path) -> None:
    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    (blocks / "DriveBlock.st").write_text(
        "FUNCTION_BLOCK DriveBlock\nVAR_INPUT\n    Enable : BOOL;\nEND_VAR\n"
        "VAR_OUTPUT\n    Running : BOOL;\nEND_VAR\n"
        "Running := Enable;\nEND_FUNCTION_BLOCK\n"
    )
    main = project / "pous/programs/main.st"
    main.write_text(
        "PROGRAM main\nVAR\n    drive : DriveBlock;\n    ready : BOOL;\n"
        "    runFlag : BOOL;\n    Enable : BOOL;\nEND_VAR\n"
        "drive.Enable := ready;\nrunFlag := drive.Running;\n"
        "Enable := FALSE;\nEND_PROGRAM\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    for name, kind, line, column in (
        ("DriveBlock.Enable", "qualified_write", 1, 1),
        ("DriveBlock.Running", "qualified_read", 2, 12),
    ):
        result = find_references(str(project), name, direction="outgoing", pou_name="main")
        assert result["target"]["resolution"] == "resolved", result
        assert [(site["kind"], site["resolution"], site["line"], site["column"])
                for site in result["references"]] == [(kind, "resolved", line, column)], result
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before
    main.write_text(main.read_text().replace("drive.Enable", "drive.Unknown"))
    incomplete = find_references(str(project), "DriveBlock.Enable", direction="outgoing", pou_name="main")
    assert incomplete["completeness"] == "partial"
    assert not any(site["resolution"] == "resolved" for site in incomplete["references"])



@pytest.mark.parametrize("target,anchor,name", [
    ({"owner": "Wrong", "member": "state", "path": "datatypes/MotorState.dt"},
     "member_root", "state"),
    ({"owner": "main", "member": "state", "path": "pous/programs/main.st"},
     "member_root", "state"),
    ({"owner": "MotorState", "member": "Off", "path": "datatypes/MotorState.dt"},
     "named_argument", "state"),
])
def test_native_member_binding_rejects_mismatched_target(
    project: Path, monkeypatch: pytest.MonkeyPatch,
    target: dict[str, str], anchor: str, name: str,
) -> None:
    monkeypatch.setattr(native_project, "invoke_native", lambda *args, **kwargs: {
        "status": "analyzed", "reason": "probe", "bindings": [],
        "memberBindings": [{
            "role": "write", "anchor": anchor, "name": name,
            "location": {"path": "pous/programs/main.st", "line": 5, "column": 1},
            "target": target,
        }],
    })
    evidence = native_project.inspect_native_call_sites(str(project))
    assert evidence.snapshot is None
    assert not evidence.members
    assert evidence.status.startswith("incomplete")



@pytest.mark.parametrize("language", ["ld", "fbd"])
def test_native_mixed_graph_signature_and_local_references(project: Path, language: str) -> None:
    from openplc_engineering_mcp.openplc.native_bridge import invoke_native

    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    declarations = "VAR_INPUT\n    enable : BOOL;\nEND_VAR\nVAR_OUTPUT\n    done : BOOL;\nEND_VAR"
    spec = (
        {"rungs": [{"elements": [
            {"kind": "contact", "variable": "enable"}, {"kind": "coil", "variable": "done"},
        ]}]}
        if language == "ld" else {
            "nodes": [
                {"id": "enableNode", "kind": "input-variable", "variable": "enable"},
                {"id": "doneNode", "kind": "output-variable", "variable": "done"},
            ],
            "edges": [{"source": "enableNode", "source_port": "output-variable",
                       "target": "doneNode", "target_port": "input-variable"}],
        }
    )
    body = invoke_native(
        "build_graph", declarations, language=language, name="GraphFB",
        kind="function-block", spec=json.dumps(spec),
    )
    graph_path = blocks / f"GraphFB.{language}"
    graph_path.write_text(
        f"FUNCTION_BLOCK GraphFB\n{declarations}\n\n{json.dumps(body, indent=2)}\nEND_FUNCTION_BLOCK\n"
    )
    (project / "pous/programs/main.st").write_text(
        "PROGRAM main\nVAR\n    graphUnit : GraphFB;\n    ready : BOOL;\n"
        "    doneFlag : BOOL;\nEND_VAR\ngraphUnit(Enable := ready, Done => doneFlag);\nEND_PROGRAM\n"
    )
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    refs = find_references(str(project), "GraphFB")
    assert [(s["pou_name"], s["kind"], s["resolution"], s["line"], s["column"])
            for s in refs["references"]] == [("main", "call", "resolved", 1, 1)], refs
    for target, role, formal_role in (
        ("enable", "read", "qualified_write"), ("done", "write", "qualified_read"),
    ):
        result = find_references(str(project), f"GraphFB.{target}")
        assert {(s["pou_name"], s["kind"], s["resolution"], s["scope"])
                for s in result["references"]} == {
            ("GraphFB", role, "resolved", "graph"), ("main", formal_role, "resolved", "body"),
        }, result
        assert all(s["node_id"] and s["rung_id"] and s["line"] is None
                   for s in result["references"] if s["scope"] == "graph")
    deps = get_dependencies(str(project), "main")
    assert [edge["site"] for edge in deps["dependencies"]
            if edge["target"] == "GraphFB" and edge["kind"] == "call"] == refs["references"]
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # A stale/mismatched cached node type cannot prove a local access,
    # even when the owner declaration and textual name still match.
    rung = body["rungs"][0] if language == "ld" else body["rung"]
    read_node = next(n for n in rung["nodes"] if n["type"] in ("contact", "input-variable"))
    read_node["data"]["variable"]["type"]["value"] = "INT"
    graph_path.write_text(
        f"FUNCTION_BLOCK GraphFB\n{declarations}\n\n{json.dumps(body, indent=2)}\nEND_FUNCTION_BLOCK\n"
    )
    stale = find_references(str(project), "GraphFB.enable", direction="outgoing", pou_name="GraphFB")
    assert stale["references"] and not any(s["resolution"] == "resolved" for s in stale["references"]), stale

    # Duplicate persisted identity must never become qualified navigation.
    rung["nodes"].append(rung["nodes"][0])
    graph_path.write_text(
        f"FUNCTION_BLOCK GraphFB\n{declarations}\n\n{json.dumps(body, indent=2)}\nEND_FUNCTION_BLOCK\n"
    )
    invalid = find_references(str(project), "GraphFB.enable")
    assert not any(s["resolution"] == "resolved" for s in invalid["references"]), invalid
