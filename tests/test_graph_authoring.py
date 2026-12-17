"""Public LD/FBD domain authoring, guarded publication and native compilation."""

from __future__ import annotations

import json
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest
from conftest import copy_native_library
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import native_bridge
from openplc_engineering_mcp.openplc.compiler import compile_project
from openplc_engineering_mcp.openplc.lifecycle import create_project
from openplc_engineering_mcp.openplc.native_project import inspect_native_call_sites
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou, delete_pou, rename_pou
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.pous import read_pou, update_pou
from openplc_engineering_mcp.openplc.references import find_references, get_dependencies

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


@pytest.mark.parametrize(("language", "spec"), [("ld", LD), ("fbd", FBD)])
def test_editor_impact_and_qualified_graph_site_share_anchor(
    project: Path, language: str, spec: dict,
) -> None:
    (project / "project.json").write_text(json.dumps({
        "meta": {"name": "Graph", "type": "plc-project"},
        "data": {"pous": [], "dataTypes": [], "libraries": [], "globalVariableLists": [],
                 "configuration": {"resource": {"tasks": [], "instances": [], "globalVariables": []}}},
    }))
    create_pou(str(project), "Demo", "program", language, True,
               declarations_text=DECLARATIONS, graph_spec=spec)
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    result = find_references(str(project), "Demo.enable", native_evidence=True)
    assert "native_evidence" in result
    impact = result["native_evidence"]["variable_impact"]
    assert impact["status"] == "analyzed"
    nodes = {item["nodeId"] for item in impact["references"] if "nodeId" in item}
    qualified = [site for site in result["references"]
                 if site["kind"] == "read" and site["resolution"] == "resolved"]
    assert qualified and all(site["node_id"] in nodes for site in qualified)
    assert result["completeness"] == "partial"
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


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



@pytest.mark.parametrize(("language", "spec"), [("ld", LD), ("fbd", FBD)])
def test_native_graph_block_and_formal_pin_navigation(project: Path, language: str, spec: dict) -> None:
    create_pou(
        str(project), "Demo", "program", language, True,
        declarations_text=DECLARATIONS, graph_spec=spec,
    )
    path = project / f"pous/programs/Demo.{language}"
    envelope = split_source(path.read_text(), "program", "Demo", language)
    body = json.loads(envelope.body)
    rung = body["rungs"][0] if language == "ld" else body["rung"]
    block = next(node for node in rung["nodes"] if node["type"] == "block")
    node_id = block["id"]

    def refs(target: str, kind: str | None = None) -> list:
        result = find_references(
            str(project), target, symbol_kind=kind, direction="outgoing", pou_name="Demo",
        )
        return result["references"]

    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    timer = refs("TON", "builtin_function_block")
    assert [(s["kind"], s["resolution"], s["node_id"]) for s in timer] == [
        ("call", "resolved", node_id),
    ], timer
    instance = refs("Demo.timer")
    assert [(s["kind"], s["resolution"], s["node_id"]) for s in instance] == [
        ("instantiate", "resolved", node_id),
    ], instance
    for target, role in (("Demo.delayValue", "read"), ("Demo.elapsed", "write")):
        actual = refs(target)
        assert any(s["kind"] == role and s["resolution"] == "resolved" for s in actual), actual
        if language == "ld":
            assert any(s["node_id"] == node_id and s["resolution"] == "resolved" for s in actual), actual
    deps = get_dependencies(str(project), "Demo")
    assert [edge["site"] for edge in deps["dependencies"]
            if edge["target"] == "TON" and edge["kind"] == "call"] == timer
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # Reuse the native-built placed variant with an identical project
    # interface. The cached type is not proof: the actual ST declaration is.
    blocks = project / "pous/function-blocks"
    blocks.mkdir()
    (blocks / "TimerProbe.st").write_text(
        "FUNCTION_BLOCK TimerProbe\nVAR_INPUT\n    IN : BOOL;\n    PT : TIME;\nEND_VAR\n"
        "VAR_OUTPUT\n    Q : BOOL;\n    ET : TIME;\nEND_VAR\n"
        "Q := IN;\nET := PT;\nEND_FUNCTION_BLOCK\n"
    )
    block["data"]["variant"]["name"] = "TimerProbe"
    block["data"]["variable"]["type"]["value"] = "TimerProbe"
    declarations = envelope.declarations.replace(": TON;", ": TimerProbe;")

    def publish_body() -> None:
        path.write_text(envelope.documentation + envelope.header + declarations
                        + "\n\n" + json.dumps(body) + "\n" + envelope.terminal)

    publish_body()
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    calls = refs("TimerProbe")
    assert [(s["kind"], s["resolution"], s["node_id"]) for s in calls] == [
        ("call", "resolved", node_id),
    ], calls
    for pin, role in (("IN", "qualified_write"), ("PT", "qualified_write"),
                      ("Q", "qualified_read"), ("ET", "qualified_read")):
        sites = refs(f"TimerProbe.{pin}")
        assert [(s["kind"], s["resolution"], s["node_id"]) for s in sites] == [
            (role, "resolved", node_id),
        ], sites
        assert sites[0]["line"] is None and sites[0]["scope"] == "graph"
    deps = get_dependencies(str(project), "Demo")
    reverse = get_dependencies(str(project), "TimerProbe")
    for edges in (deps["dependencies"], reverse["reverse_dependencies"]):
        assert [e["site"] for e in edges if e["source"] == "Demo"
                and e["target"] == "TimerProbe" and e["kind"] == "call"] == calls
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # Navigation must not turn a graphical call site into an editable
    # rename span or permit deletion of a referenced project declaration.
    revision = read_pou(str(project), "TimerProbe")["content_hash"]
    with pytest.raises(ToolError, match="graphical references"):
        rename_pou(str(project), "TimerProbe", "NewTimerProbe", revision, True)
    with pytest.raises(ToolError, match="graphical references"):
        delete_pou(str(project), "TimerProbe", revision)
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # A stale association cannot qualify its formal, even if the remaining
    # block signature and scoped instance are still valid.
    if language == "ld":
        conn = next(c for c in block["data"]["connectedVariables"] if c["handleId"] == "PT")
        conn["type"] = "output"
    else:
        edge = next(e for e in rung["edges"] if e["target"] == node_id and e["targetHandle"] == "PT")
        edge["sourceHandle"] = "unknown"
    publish_body()
    assert not any(s["resolution"] == "resolved" for s in refs("TimerProbe.PT"))
    assert any(s["resolution"] == "resolved" for s in refs("TimerProbe"))

    pin = next(v for v in block["data"]["variant"]["variables"] if v["name"] == "PT")
    pin["type"]["value"] = "INT"
    publish_body()
    assert not any(s["resolution"] == "resolved" for s in refs("TimerProbe"))
    assert not any(s["resolution"] == "resolved" for s in refs("Demo.timer"))



@pytest.mark.parametrize("language", ["ld", "fbd"])
def test_native_project_function_graph_and_synthetic_return(project: Path, language: str) -> None:
    functions = project / "pous/functions"
    functions.mkdir()
    (functions / "EchoProbe.st").write_text(
        "FUNCTION EchoProbe : BOOL\nVAR_INPUT\n    flagIn : BOOL;\nEND_VAR\n"
        "EchoProbe := flagIn;\nEND_FUNCTION\n"
    )
    root, node = native_bridge._configuration()
    probe = Path(__file__).with_name("native_graph_binding_probe.cjs")
    generated = subprocess.run(
        [node, str(probe), str(root), language, "function", "EchoProbe"],
        cwd=root, env=native_bridge._environment(), capture_output=True,
        encoding="utf-8", timeout=30, check=True,
    )
    (project / f"pous/programs/GraphCaller.{language}").write_text(generated.stdout)
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    calls = find_references(str(project), "EchoProbe", direction="outgoing", pou_name="GraphCaller")
    assert [(s["kind"], s["resolution"], s["scope"]) for s in calls["references"]] == [
        ("call", "resolved", "graph"),
    ], calls
    formals = find_references(str(project), "EchoProbe.flagIn", direction="outgoing", pou_name="GraphCaller")
    assert [(s["kind"], s["resolution"], s["node_id"]) for s in formals["references"]] == [
        ("qualified_write", "resolved", calls["references"][0]["node_id"]),
    ], formals
    missing = find_references(str(project), "EchoProbe.OUT", direction="outgoing", pou_name="GraphCaller")
    assert missing["target"]["resolution"] != "resolved"
    assert not any(s["resolution"] == "resolved" for s in missing["references"])
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before



@pytest.mark.parametrize(("language", "spec"), [("ld", LD), ("fbd", FBD)])
def test_native_graph_global_and_gvl_bindings(project: Path, language: str, spec: dict) -> None:
    create_pou(
        str(project), "Demo", "program", language, True,
        declarations_text=DECLARATIONS, graph_spec=spec,
    )
    path = project / f"pous/programs/Demo.{language}"
    envelope = split_source(path.read_text(), "program", "Demo", language)
    body = json.loads(envelope.body)
    rung = body["rungs"][0] if language == "ld" else body["rung"]
    names = {
        "enable": "Permit", "done": "Plant.Ready",
        "delayValue": "Plant.Delay", "elapsed": "ElapsedGlobal",
    }
    cached: list[dict] = []
    for node in rung["nodes"]:
        data = node.get("data", {})
        variables = [data.get("variable")]
        variables.extend(conn.get("variable") for conn in data.get("connectedVariables", []))
        for variable in variables:
            if variable and variable.get("name") in names:
                variable["name"] = names[variable["name"]]
                variable["class"] = "external" if "." not in variable["name"] else "global"
                cached.append(variable)

    declarations = (
        "VAR_EXTERNAL\n    Permit : BOOL;\n    ElapsedGlobal : TIME;\nEND_VAR\n"
        "VAR\n    timer : TON;\nEND_VAR"
    )

    def publish(text: str = declarations) -> None:
        path.write_text(envelope.documentation + envelope.header + text
                        + "\n\n" + json.dumps(body) + "\n" + envelope.terminal)

    publish()
    document = json.loads((project / "project.json").read_text())

    def global_var(name: str, type_name: str, location: str = "") -> dict:
        return {
            "name": name, "class": "global", "type": {"definition": "base-type", "value": type_name},
            "location": location, "documentation": "", "initialValue": "",
        }

    data = document.setdefault("data", {})
    resource = data.setdefault("configuration", {}).setdefault("resource", {})
    resource["globalVariables"] = [global_var("Permit", "BOOL"), global_var("ElapsedGlobal", "TIME")]
    resource["tasks"] = [{"name": "Cycle", "triggering": "Cyclic", "interval": "T#20ms", "priority": 0}]
    resource["instances"] = [{"name": "DemoInstance", "task": "Cycle", "program": "Demo"}]
    data["globalVariableLists"] = [{
        "name": "Plant", "variables": [global_var("Ready", "BOOL"), global_var("Delay", "TIME")],
    }]
    metadata = project / "project.json"
    metadata.write_text(json.dumps(document))
    (project / "pous/programs/TextProbe.st").write_text(
        "PROGRAM TextProbe\nVAR_EXTERNAL\n    Permit : BOOL;\nEND_VAR\n"
        "Permit := Plant.Ready;\nEND_PROGRAM\n"
    )
    (project / "pous/programs/Shadow.st").write_text(
        "PROGRAM Shadow\nVAR\n    Permit : BOOL;\nEND_VAR\nPermit := TRUE;\nEND_PROGRAM\n"
    )

    def confirmed(name: str, owner: str = "Demo") -> list:
        result = find_references(
            str(project), name, symbol_kind="global_variable", direction="outgoing", pou_name=owner,
        )
        return [s for s in result["references"] if s["resolution"] == "resolved"]

    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    evidence = inspect_native_call_sites(str(project))
    assert evidence.snapshot is not None, evidence.status
    assert len(evidence.graph_blocks) == 1, evidence.status
    block = evidence.graph_blocks[0]
    assert {(p.name, p.actual) for p in block.pins if p.actual_global} == (
        {("PT", "Plant.Delay"), ("ET", "ElapsedGlobal")} if language == "ld" else
        {("IN", "Permit"), ("PT", "Plant.Delay"), ("Q", "Plant.Ready"), ("ET", "ElapsedGlobal")}
    ), block
    deps = get_dependencies(str(project), "Demo")
    for name, role in (
        ("Permit", "read"), ("Plant.Ready", "qualified_write"),
        ("Plant.Delay", "qualified_read"), ("ElapsedGlobal", "write"),
    ):
        sites = confirmed(name)
        assert len(sites) == 1 and sites[0]["kind"] == role and sites[0]["scope"] == "graph", sites
        assert sites[0]["node_id"] and sites[0]["rung_id"] and sites[0]["line"] is None
        assert [e["site"] for e in deps["dependencies"]
                if e["target"] == name and e["site"]["resolution"] == "resolved"] == sites
    assert [s["kind"] for s in confirmed("Plant.Ready", "TextProbe")] == ["qualified_read"]
    assert confirmed("Shadow.Permit", "Shadow") == []
    assert confirmed("Permit", "Shadow") == []
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    # Cached types cannot establish declaration identity. Check the actual
    # connected pins and the persisted graph variable nodes independently.
    for variable in cached:
        if variable["name"] == "Plant.Delay":
            variable["type"]["value"] = "INT"
    publish()
    assert confirmed("Plant.Delay") == []
    assert confirmed("Plant.Ready")

    # A GVL's constant qualifier and resource input address survive as
    # metadata restrictions even when the lowering cannot express them.
    data["globalVariableLists"][0]["qualifier"] = "CONSTANT"
    resource["globalVariables"][1]["location"] = "%IW0"
    metadata.write_text(json.dumps(document))
    assert confirmed("Plant.Ready") == []
    assert confirmed("ElapsedGlobal") == []

    # Removing a resource external (leaving a same-spelled local) must not
    # promote a cached global label to a global declaration reference.
    publish(declarations.replace("VAR_EXTERNAL\n    Permit : BOOL;", "VAR\n    Permit : BOOL;"))
    assert confirmed("Permit") == []
