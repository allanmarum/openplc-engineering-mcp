"""Common structured POU inspection and graphical domain graph tests."""

import hashlib
import json
from pathlib import Path

import pytest

from openplc_engineering_mcp.openplc import graphical, pous
from openplc_engineering_mcp.openplc.graphical import parse_pou_envelope
from openplc_engineering_mcp.openplc.overview import get_project_overview
from openplc_engineering_mcp.openplc.pous import list_pous, read_pou
from openplc_engineering_mcp.openplc.variables import list_variables


def _write_project(root: Path) -> Path:
    project = root / "project"
    project.mkdir()
    (project / "project.json").write_text(
        json.dumps({"meta": {"name": "Structured", "type": "plc-project"}}),
        encoding="utf-8",
    )
    programs = project / "pous" / "programs"
    programs.mkdir(parents=True)
    functions = project / "pous" / "functions"
    functions.mkdir(parents=True)
    return project


def test_read_pou_st_returns_content_and_structure(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    content = (
        "(* Demo program *)\n"
        "PROGRAM MAIN\n"
        "VAR\n"
        "    counter : INT := 0;\n"
        "END_VAR\n"
        "counter := counter + 1;\n"
        "END_PROGRAM\n"
    )
    (project / "pous" / "programs" / "MAIN.st").write_bytes(content.encode("utf-8"))

    result = read_pou(str(project), "MAIN")
    assert result["content"] == content
    assert result["content_hash"] == (
        "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
    )
    assert result["body_kind"] == "textual"
    assert result["documentation"] == "Demo program"
    assert result["return_type"] is None
    assert result["body_text"] is not None
    assert "counter := counter + 1;" in result["body_text"]
    assert result["graph"] is None
    assert result["analysis_completeness"] == "complete"


def test_read_pou_function_return_type(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    content = (
        "FUNCTION AddTen : INT\n"
        "VAR_INPUT\n"
        "    value : INT;\n"
        "END_VAR\n"
        "    AddTen := value + 10;\n"
        "END_FUNCTION\n"
    )
    (project / "pous" / "functions" / "AddTen.st").write_text(content, encoding="utf-8")
    result = read_pou(str(project), "AddTen")
    assert result["return_type"] == "INT"
    assert result["type"] == "function"


def test_list_pous_includes_structured_fields(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    (project / "pous" / "programs" / "MAIN.st").write_text(
        "PROGRAM MAIN\nEND_PROGRAM\n", encoding="utf-8"
    )
    pous = list_pous(str(project))
    assert len(pous) == 1
    assert pous[0]["body_kind"] == "textual"
    assert pous[0]["analysis_completeness"] == "complete"
    assert "name" in pous[0] and "path" in pous[0]


def test_parse_ld_graphical_envelope(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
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
                            "handles": [
                                {"id": "left-rail", "position": "right", "type": "source"}
                            ],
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
                            "handles": [
                                {"id": "right-rail", "position": "left", "type": "target"}
                            ],
                        },
                    },
                ],
                "edges": [
                    {
                        "id": "e1",
                        "source": "left-rail",
                        "sourceHandle": "left-rail",
                        "target": "CONTACT_1",
                        "targetHandle": "input",
                    },
                    {
                        "id": "e2",
                        "source": "CONTACT_1",
                        "sourceHandle": "output",
                        "target": "COIL_1",
                        "targetHandle": "input",
                    },
                    {
                        "id": "e3",
                        "source": "COIL_1",
                        "sourceHandle": "output",
                        "target": "right-rail",
                        "targetHandle": "right-rail",
                    },
                ],
            }
        ],
    }
    content = (
        "PROGRAM main_ld\n"
        "VAR\n"
        "    start : BOOL;\n"
        "    run : BOOL;\n"
        "END_VAR\n"
        "\n"
        + json.dumps(ld_body, indent=2)
        + "\n"
        + "END_PROGRAM\n"
    )
    (project / "pous" / "programs" / "main_ld.ld").write_bytes(content.encode("utf-8"))

    result = read_pou(str(project), "main_ld")
    assert result["body_kind"] == "graphical"
    assert result["graph"] is not None
    assert result["graph"]["language"] == "ld"
    assert len(result["graph"]["rungs"]) == 1
    rung = result["graph"]["rungs"][0]
    kinds = [node["kind"] for node in rung["nodes"]]
    assert kinds == ["powerRail", "contact", "coil", "powerRail"]
    contact = next(node for node in rung["nodes"] if node["id"] == "CONTACT_1")
    assert contact["variant"] == "negated"
    assert contact["label"] == "start"
    assert {port["id"] for port in contact["ports"]} == {"input", "output"}
    assert len(rung["edges"]) == 3
    assert rung["edges"][0]["source_port"] == "left-rail"
    assert result["content"] == content
    assert result["content_hash"] == (
        "sha256:" + hashlib.sha256(content.encode("utf-8")).hexdigest()
    )


def test_parse_fbd_graphical_envelope(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    fbd_body = {
        "name": "main_fbd",
        "rung": {
            "comment": "",
            "nodes": [
                {
                    "id": "BLOCK_1",
                    "type": "block",
                    "position": {"x": 0, "y": 0},
                    "data": {
                        "numericId": "1",
                        "executionOrder": 0,
                        "variant": {
                            "name": "TON",
                            "type": "function-block",
                            "variables": [
                                {"name": "IN", "class": "input"},
                                {"name": "Q", "class": "output"},
                            ],
                        },
                        "variable": {"name": "TON0"},
                        "handles": [
                            {"id": "IN", "position": "left", "type": "target"},
                            {"id": "Q", "position": "right", "type": "source"},
                        ],
                    },
                },
                {
                    "id": "INPUT_1",
                    "type": "input-variable",
                    "position": {"x": 100, "y": 0},
                    "data": {
                        "variant": "input-variable",
                        "variable": {"name": "enable"},
                        "handles": [
                            {"id": "output-variable", "position": "right", "type": "source"}
                        ],
                    },
                },
            ],
            "edges": [
                {
                    "id": "e1",
                    "source": "INPUT_1",
                    "sourceHandle": "output-variable",
                    "target": "BLOCK_1",
                    "targetHandle": "IN",
                }
            ],
        },
    }
    content = (
        "PROGRAM main_fbd\n"
        "VAR\n"
        "    enable : BOOL;\n"
        "    TON0 : TON;\n"
        "END_VAR\n"
        "\n"
        + json.dumps(fbd_body, indent=2)
        + "\n"
        + "END_PROGRAM\n"
    )
    (project / "pous" / "programs" / "main_fbd.fbd").write_text(content, encoding="utf-8")

    result = read_pou(str(project), "main_fbd")
    assert result["body_kind"] == "graphical"
    graph = result["graph"]
    assert graph is not None
    assert graph["language"] == "fbd"
    assert len(graph["rungs"]) == 1
    nodes = graph["rungs"][0]["nodes"]
    block = next(node for node in nodes if node["id"] == "BLOCK_1")
    assert block["block_type"] == "TON"
    assert block["instance_name"] == "TON0"
    assert "IN" in block["pins"] and "Q" in block["pins"]
    input_var = next(node for node in nodes if node["id"] == "INPUT_1")
    assert {port["id"] for port in input_var["ports"]} == {"output-variable"}
    edge = graph["rungs"][0]["edges"][0]
    assert edge["source_port"] == "output-variable"
    assert edge["target_port"] == "IN"


def test_hybrid_python_body_kind(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    fbs = project / "pous" / "function-blocks"
    fbs.mkdir(parents=True)
    content = (
        "FUNCTION_BLOCK PyBlock\n"
        "VAR_INPUT\n"
        "    enable : BOOL;\n"
        "END_VAR\n"
        "def block_loop():\n"
        "    return None\n"
        "END_FUNCTION_BLOCK\n"
    )
    (fbs / "PyBlock.py").write_text(content, encoding="utf-8")
    result = read_pou(str(project), "PyBlock")
    assert result["body_kind"] == "hybrid"
    assert result["analysis_completeness"] == "partial"
    assert any("Python" in note or "python" in note for note in result["analysis_limitations"])


def test_parse_pou_envelope_does_not_mutate_content(tmp_path: Path) -> None:
    content = "PROGRAM MAIN\nVAR\nEND_VAR\nEND_PROGRAM\n"
    envelope = parse_pou_envelope(content, "program", "MAIN", "st")
    assert envelope["body_kind"] == "textual"
    assert content.endswith("END_PROGRAM\n")


def test_read_bom_prefixed_pou_without_documentation(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    content = "\ufeffPROGRAM MAIN\nVAR\nEND_VAR\nx := 1;\nEND_PROGRAM\n"
    (project / "pous" / "programs" / "MAIN.st").write_bytes(content.encode("utf-8"))
    result = read_pou(str(project), "MAIN")
    assert result["content"] == content
    assert result["body_text"] == "x := 1;"
    assert result["analysis_completeness"] == "complete"


def test_read_body_does_not_truncate_at_quoted_or_commented_keyword(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    body = "(* END_PROGRAM *)\nx := 'END_VAR';\ny := 2;"
    source = "PROGRAM MAIN\nVAR\n x : STRING;\nEND_VAR\n" + body + "\nEND_PROGRAM\n"
    (project / "pous/programs/MAIN.st").write_text(source, encoding="utf-8")
    result = read_pou(str(project), "MAIN")
    assert result["body_text"] == body
    assert result["content"] == source


def test_invalid_graph_shape_is_not_reported_as_empty_native_diagram(tmp_path: Path) -> None:
    project = _write_project(tmp_path)
    (project / "pous/programs/MAIN.ld").write_text("PROGRAM MAIN\n{}\nEND_PROGRAM\n")
    result = read_pou(str(project), "MAIN")
    assert result["analysis_completeness"] == "unsupported"
    assert result["graph"] is None


def test_targeted_inspection_does_not_read_unrelated_pou(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_project(tmp_path)
    source = "PROGRAM MAIN\nVAR\n    counter : INT;\nEND_VAR\ncounter := ;\nEND_PROGRAM\n"
    (project / "pous/programs/MAIN.st").write_text(source, encoding="utf-8")
    (project / "pous/programs/Other.st").write_text("unrepairable body", encoding="utf-8")
    original = pous._read_source
    reads: list[str] = []

    def tracked(root: Path, name: str, relative: str) -> tuple[bytes, str]:
        reads.append(name)
        return original(root, name, relative)

    monkeypatch.setattr(pous, "_read_source", tracked)
    assert get_project_overview(str(project))["pous"]["programs"] == ["MAIN", "Other"]
    assert reads == []
    assert read_pou(str(project), "MAIN")["content"] == source
    assert reads == ["MAIN"]
    assert list_variables(str(project), "MAIN")[0]["name"] == "counter"
    assert reads == ["MAIN", "MAIN"]
    assert list_pous(str(project))[1]["analysis_completeness"] == "unsupported"


def test_invalid_native_header_keeps_raw_source_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = _write_project(tmp_path)
    source = "PROGRAM MAIN\nEND_PROGRAM\n"
    (project / "pous/programs/MAIN.st").write_text(source, encoding="utf-8")
    monkeypatch.setattr(graphical, "invoke_native", lambda *args, **kwargs: {"name": "MAIN"})
    result = read_pou(str(project), "MAIN")
    assert result["content"] == source
    assert result["content_hash"] == "sha256:" + hashlib.sha256(source.encode()).hexdigest()
    assert result["analysis_completeness"] == "unsupported"
    assert result["analysis_limitations"] == ["Invalid native POU header result"]
