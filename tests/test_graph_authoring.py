"""Public LD/FBD domain authoring, guarded publication and native compilation."""

from __future__ import annotations

import json
import shutil
from copy import deepcopy
from pathlib import Path

import pytest
from conftest import copy_native_library
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.compiler import compile_project
from openplc_engineering_mcp.openplc.lifecycle import create_project
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.pous import read_pou, update_pou

DECLARATIONS = """VAR
    enable : BOOL;
    done : BOOL;
    timer : TON;
    delayValue : TIME;
    elapsed : TIME;
END_VAR"""

LD = {"rungs": [{"comment": "Native timer", "elements": [
    {"kind": "contact", "variable": "enable"},
    {"kind": "block", "block_type": "TON", "instance_name": "timer",
     "pins": [{"pin": "PT", "variable": "delayValue"}, {"pin": "ET", "variable": "elapsed"}]},
    {"kind": "coil", "variable": "done"},
]}]}
FBD = {
    "nodes": [
        {"id": "enableNode", "kind": "input-variable", "variable": "enable"},
        {"id": "delayNode", "kind": "input-variable", "variable": "delayValue"},
        {"id": "timerNode", "kind": "block", "block_type": "TON", "instance_name": "timer"},
        {"id": "doneNode", "kind": "output-variable", "variable": "done"},
        {"id": "elapsedNode", "kind": "output-variable", "variable": "elapsed"},
    ],
    "edges": [
        {"source": s, "source_port": sp, "target": t, "target_port": tp}
        for s, sp, t, tp in [
            ("enableNode", "output-variable", "timerNode", "IN"),
            ("delayNode", "output-variable", "timerNode", "PT"),
            ("timerNode", "Q", "doneNode", "input-variable"),
            ("timerNode", "ET", "elapsedNode", "input-variable"),
        ]
    ],
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    pool = tmp_path / "pool"
    pool.mkdir()
    copy_native_library(pool / "standard.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(pool))
    root = tmp_path / "project"
    (root / "pous/programs").mkdir(parents=True)
    (root / "project.json").write_text(json.dumps({"meta": {"name": "Graph", "type": "plc-project"}}))
    return root


@pytest.mark.parametrize(("language", "spec"), [("ld", LD), ("fbd", FBD)])
def test_graph_creation_and_revision_checked_replacement(project: Path, language: str, spec: dict) -> None:
    created = create_pou(
        str(project), "Demo", "program", language, True,
        declarations_text=DECLARATIONS, documentation="keep me", graph_spec=spec,
    )
    before = read_pou(str(project), "Demo")
    assert before["graph"] is not None
    original = split_source(before["content"], "program", "Demo", language)
    assert created["content_hash"] == before["content_hash"]
    empty = {"rungs": []} if language == "ld" else {"nodes": [], "edges": []}
    updated = update_pou(str(project), "Demo", None, before["content_hash"], graph_spec=empty)
    after = read_pou(str(project), "Demo")
    final = split_source(after["content"], "program", "Demo", language)
    assert final.documentation == original.documentation
    assert final.header == original.header
    assert final.declarations == original.declarations
    assert final.terminal == original.terminal
    assert updated["content_hash"] == after["content_hash"] != before["content_hash"]
    with pytest.raises(ToolError, match="changed since"):
        update_pou(str(project), "Demo", None, before["content_hash"], graph_spec=spec)


@pytest.mark.parametrize(("language", "spec", "error"), [
    ("ld", {"rungs": [{"elements": [{"kind": "coil", "variable": "missing"}]}]}, "Declared elementary"),
    ("ld", {"rungs": [{"elements": [{"kind": "coil", "variable": "elapsed"}]}]}, "Incompatible type"),
    ("ld", {"rungs": [{"elements": [{"kind": "contact", "variable": "enable"}]}]}, "end in one coil"),
    ("ld", {"rungs": [{"elements": [{"kind": "parallel"}]}]}, "Invalid graph spec"),
    ("fbd", {"nodes": [], "edges": [], "raw": {}}, "Invalid graph spec"),
    ("fbd", {"nodes": [{"id": "one", "kind": "output-variable", "variable": "done"}], "edges": []},
     "Unconnected input"),
])
def test_bad_graph_never_publishes(project: Path, language: str, spec: dict, error: str) -> None:
    with pytest.raises(ToolError, match=error):
        create_pou(
            str(project), "Demo", "program", language, True,
            declarations_text=DECLARATIONS, graph_spec=spec,
        )
    assert not list((project / "pous/programs").iterdir())


def test_bad_fbd_replacement_keeps_exact_bytes(project: Path) -> None:
    created = create_pou(
        str(project), "Demo", "program", "fbd", True,
        declarations_text=DECLARATIONS, graph_spec=FBD,
    )
    path = project / "pous/programs/Demo.fbd"
    original = path.read_bytes()
    bad = deepcopy(FBD)
    bad["edges"].append(bad["edges"][0])
    with pytest.raises(ToolError, match="Multiple drivers"):
        update_pou(str(project), "Demo", None, created["content_hash"], graph_spec=bad)
    assert path.read_bytes() == original
    with pytest.raises(ToolError, match="not writable"):
        update_pou(
            str(project), "Demo", None, created["content_hash"],
            declarations_text=(
                DECLARATIONS.replace("    done : BOOL;\n", "") + "\nVAR_INPUT\n done : BOOL;\nEND_VAR"
            ),
            graph_spec=FBD,
        )
    assert path.read_bytes() == original


@pytest.mark.skipif(shutil.which("openplc-cli") is None, reason="native compiler required")
@pytest.mark.parametrize(("language", "spec"), [("ld", LD), ("fbd", FBD)])
def test_public_native_timer_graph_compiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, language: str, spec: dict,
) -> None:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    project = Path(create_project("NativeGraph", str(tmp_path), language=language)["path"])
    configuration_path = project / "devices/configuration.json"
    configuration = json.loads(configuration_path.read_text())
    configuration["deviceBoard"] = "OpenPLC Runtime v4"
    configuration_path.write_text(json.dumps(configuration))
    original = read_pou(str(project), "main")
    update_pou(
        str(project), "main", None, original["content_hash"],
        declarations_text=DECLARATIONS, graph_spec=spec,
    )
    result = compile_project(str(project))
    assert result["success"], result
