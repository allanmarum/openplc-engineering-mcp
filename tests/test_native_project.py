"""Native snapshot projection and reference evidence through the public functions."""

import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import native_project
from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.native_project import capture_native_project, inspect_native_project
from openplc_engineering_mcp.openplc.overview import get_project_overview
from openplc_engineering_mcp.openplc.project import validate_project
from openplc_engineering_mcp.openplc.references import find_references
from openplc_engineering_mcp.openplc.variables import list_variables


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
