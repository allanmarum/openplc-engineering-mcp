"""Conservative native LD/FBD project-function refactoring."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from conftest import copy_native_library
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import native_bridge, pou_refactor, pou_transaction
from openplc_engineering_mcp.openplc.native_project import NativeCallEvidence
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou, rename_pou
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.pous import read_pou


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    pool = tmp_path / "pool"
    pool.mkdir()
    copy_native_library(pool / "standard.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(pool))
    root = tmp_path / "project"
    for folder in ("programs", "functions", "function-blocks"):
        (root / "pous" / folder).mkdir(parents=True)
    (root / "project.json").write_text(json.dumps({"meta": {"name": "Graph", "type": "plc-project"}}))
    return root


def make_graph(project: Path, language: str) -> tuple[str, str]:
    created = create_pou(
        str(project), "EchoProbe", "function", "st", True,
        declarations_text="VAR_INPUT\n    flagIn : BOOL;\nEND_VAR",
        body_text="EchoProbe := flagIn;", return_type="BOOL",
    )
    root, node = native_bridge._configuration()
    probe = Path(__file__).with_name("native_graph_binding_probe.cjs")
    generated = subprocess.run(
        [node, str(probe), str(root), language, "function", "EchoProbe"],
        cwd=root, env=native_bridge._environment(), capture_output=True,
        encoding="utf-8", timeout=30, check=True,
    )
    caller = project / f"pous/programs/GraphCaller.{language}"
    caller.write_text(generated.stdout)
    return created["content_hash"], read_pou(str(project), "GraphCaller")["content_hash"]


def files(project: Path) -> dict[str, bytes]:
    return {p.relative_to(project).as_posix(): p.read_bytes() for p in project.rglob("*") if p.is_file()}


def rewrite_graph(project: Path, language: str, mutation) -> None:
    path = project / f"pous/programs/GraphCaller.{language}"
    source = split_source(path.read_text(), "program", "GraphCaller", language)
    graph = json.loads(source.body)
    rung = graph["rungs"][0] if language == "ld" else graph["rung"]
    node = next(n for n in rung["nodes"] if n["type"] == "block")
    mutation(graph, rung, node)
    path.write_text(source.documentation + source.header + source.declarations
                    + "\n" + json.dumps(graph) + "\n" + source.terminal)


@pytest.mark.parametrize("language", ["ld", "fbd"])
def test_rename_proven_graphical_function_preserves_other_bytes(project: Path, language: str) -> None:
    target, caller = make_graph(project, language)
    path = f"pous/programs/GraphCaller.{language}"
    before = files(project)
    with pytest.raises(ToolError, match="expected_reference_hashes"):
        rename_pou(str(project), "EchoProbe", "NewEcho", target, True)
    assert files(project) == before
    result = rename_pou(str(project), "EchoProbe", "NewEcho", target, True, {path: caller})
    after = files(project)
    assert after[path] == before[path].replace(b'"EchoProbe"', b'"NewEcho"')
    assert after["project.json"] == before["project.json"]
    assert path in {item["path"] for item in result["affected_files"]}
    assert read_pou(str(project), "NewEcho")["body_text"] == "NewEcho := flagIn;"
    assert read_pou(str(project), "GraphCaller")["graph"] is not None
    assert target != result["content_hash"]


@pytest.mark.parametrize("language", ["ld", "fbd"])
@pytest.mark.parametrize("damage", ["unknown", "pin", "wire", "stale"])
def test_ambiguous_graphical_reference_never_changes_bytes(project: Path, language: str, damage: str) -> None:
    target, _ = make_graph(project, language)
    if damage == "unknown":
        rewrite_graph(project, language, lambda graph, rung, node: graph.update({"extension": "EchoProbe"}))
    elif damage == "pin":
        def change_pin(graph, rung, node):
            node["data"]["variant"]["variables"][0]["type"]["value"] = "INT"
        rewrite_graph(project, language, change_pin)
    elif damage == "wire":
        def change_wire(graph, rung, node):
            edge = next(e for e in rung["edges"] if e["target"] == node["id"])
            edge["targetHandle"] = "unknown"
        rewrite_graph(project, language, change_wire)
    caller = read_pou(str(project), "GraphCaller")["content_hash"]
    before = files(project)
    if damage == "stale":
        caller = "sha256:" + "0" * 64
    with pytest.raises(ToolError):
        rename_pou(str(project), "EchoProbe", "NewEcho", target, True,
                   {f"pous/programs/GraphCaller.{language}": caller})
    assert files(project) == before


@pytest.mark.parametrize("language", ["ld", "fbd"])
def test_graphical_rename_failed_transaction_rolls_back(
    project: Path, language: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target, caller = make_graph(project, language)
    before = files(project)
    original = pou_transaction._publish
    count = 0

    def fail_second(path: Path, expected: bytes | None, staged: Path | None) -> None:
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("injected publication failure")
        original(path, expected, staged)

    monkeypatch.setattr(pou_transaction, "_publish", fail_second)
    with pytest.raises(ToolError, match="injected publication failure"):
        rename_pou(str(project), "EchoProbe", "NewEcho", target, True,
                   {f"pous/programs/GraphCaller.{language}": caller})
    assert files(project) == before


def test_navigation_candidates_cannot_replace_independent_native_proof(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    target, caller = make_graph(project, "fbd")
    before = files(project)
    monkeypatch.setattr(pou_refactor, "inspect_native_call_sites", lambda _: NativeCallEvidence(
        None, frozenset(), "incomplete: injected failure",
    ))
    with pytest.raises(ToolError, match="native graphical binding is incomplete"):
        rename_pou(str(project), "EchoProbe", "NewEcho", target, True,
                   {"pous/programs/GraphCaller.fbd": caller})
    assert files(project) == before


def test_rename_checks_both_graphical_callers_before_any_publication(project: Path) -> None:
    target, ld_revision = make_graph(project, "ld")
    root, node = native_bridge._configuration()
    probe = Path(__file__).with_name("native_graph_binding_probe.cjs")
    generated = subprocess.run(
        [node, str(probe), str(root), "fbd", "function", "EchoProbe"],
        cwd=root, env=native_bridge._environment(), capture_output=True,
        encoding="utf-8", timeout=30, check=True,
    ).stdout
    generated = generated.replace("PROGRAM GraphCaller", "PROGRAM GraphOther", 1)
    generated = generated.replace('"name": "GraphCaller"', '"name": "GraphOther"', 1)
    (project / "pous/programs/GraphOther.fbd").write_text(generated)
    fbd_revision = read_pou(str(project), "GraphOther")["content_hash"]
    revisions = {"pous/programs/GraphCaller.ld": ld_revision,
                 "pous/programs/GraphOther.fbd": fbd_revision}
    before = files(project)
    with pytest.raises(ToolError, match="expected_reference_hashes"):
        rename_pou(str(project), "EchoProbe", "NewEcho", target, True,
                   {"pous/programs/GraphCaller.ld": ld_revision})
    assert files(project) == before
    result = rename_pou(str(project), "EchoProbe", "NewEcho", target, True, revisions)
    assert len(result["affected_files"]) == 4
    for path in revisions:
        assert (project / path).read_bytes() == before[path].replace(b'"EchoProbe"', b'"NewEcho"')
