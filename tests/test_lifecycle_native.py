"""Native openplc-cli create/compile evidence when the real CLI is available."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import native_bridge
from openplc_engineering_mcp.openplc.compiler import compile_project
from openplc_engineering_mcp.openplc.lifecycle import (
    clone_project,
    create_project,
    export_project,
    import_project,
    update_project_metadata,
)
from openplc_engineering_mcp.openplc.native_project import inspect_native_project
from openplc_engineering_mcp.openplc.overview import get_project_overview
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou, delete_pou, duplicate_pou, rename_pou
from openplc_engineering_mcp.openplc.pous import read_pou, update_pou
from openplc_engineering_mcp.openplc.project import validate_project
from openplc_engineering_mcp.openplc.recovery import RECOVERY_RECORD

pytestmark = pytest.mark.skipif(
    shutil.which("openplc-cli") is None,
    reason="openplc-cli not available on PATH for native lifecycle evidence",
)

_VALIDATION_PINS = Path(__file__).resolve().parents[1] / "environment" / "validation.json"


@pytest.fixture
def workspace_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "native-ws"
    root.mkdir()
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(root))
    return root


def _validation_target() -> str:
    pins = json.loads(_VALIDATION_PINS.read_text(encoding="utf-8"))
    target = pins["openplc"]["target"]
    assert isinstance(target, str) and target
    return target


def _select_validation_target(project_path: str) -> str:
    """Point the created project at the pinned compile-only validation target.

    ``openplc-cli create`` writes the schema default board (``OpenPLC Simulator``).
    D1 qualification is compile-only against ``environment/validation.json``
    ``openplc.target`` (``OpenPLC Runtime v4``), matching
    ``scripts/verify-validation-environment.py``. Simulator is not part of the
    qualified baseline and need not compile on the Ubuntu validation host.
    """
    target = _validation_target()
    device = Path(project_path) / "devices" / "configuration.json"
    configuration = json.loads(device.read_text(encoding="utf-8"))
    configuration["deviceBoard"] = target
    device.write_text(json.dumps(configuration, indent=2) + "\n", encoding="utf-8")
    return target


def test_native_cli_version_reports_success() -> None:
    executable = shutil.which("openplc-cli")
    assert executable is not None
    result = subprocess.run(
        [executable, "--version"], capture_output=True, text=True, timeout=60, check=False
    )
    assert result.returncode == 0
    payload = json.loads(result.stdout.strip().splitlines()[-1])
    assert payload.get("ok") is True
    assert payload.get("version") == "4.4.0"


def test_native_create_and_compile_default_project(workspace_root: Path) -> None:
    created = create_project("NativeDefault", str(workspace_root), language="st")
    project_path = created["path"]
    validated = validate_project(project_path)
    assert validated["valid"] is True
    assert validated["type"] == "plc-project"
    target = _select_validation_target(project_path)
    overview = get_project_overview(project_path)
    assert overview["pous"]["programs"]
    assert "project.json" in overview["files"]
    io = overview["io"]
    assert io is not None
    assert io["device_board"] == target

    compile_result = compile_project(project_path)
    # Native compile of a CLI-created project must succeed for the pinned
    # validation target on this host.
    assert compile_result["success"] is True, compile_result
    assert compile_result["exit_code"] == 0
    output = compile_result["output"]
    assert isinstance(output, dict), compile_result
    assert output.get("target") == target


def test_native_create_library(workspace_root: Path) -> None:
    created = create_project("NativeLib", str(workspace_root), project_type="plc-library")
    validated = validate_project(created["path"])
    assert validated["type"] == "plc-library"
    assert (Path(created["path"]) / "library.json").is_file()



def test_native_lifecycle_round_trip_compiles(workspace_root: Path) -> None:
    created = create_project("NativeRoundTrip", str(workspace_root), language="st")
    project = Path(created["path"])
    target = _select_validation_target(str(project))
    revision = validate_project(str(project))["content_hash"]
    assert revision is not None
    updated = update_project_metadata(str(project), revision, name="NativeRenamed")
    assert updated["name"] == "NativeRenamed"
    assert not (project / RECOVERY_RECORD).exists()
    clone = clone_project(str(project), str(workspace_root), name="NativeClone")
    archive = workspace_root / "native.zip"
    export_project(str(project), str(archive))
    imported = import_project(str(archive), str(workspace_root), name="NativeImport")
    source_pous = {
        file.relative_to(project): file.read_bytes() for file in project.glob("pous/**/*.st")
    }
    assert source_pous
    for result in (clone, imported):
        destination = Path(result["path"])
        assert not (destination / RECOVERY_RECORD).exists()
        assert {file: (destination / file).read_bytes() for file in source_pous} == source_pous
        compiled = compile_project(str(destination))
        assert compiled["success"], compiled
        output = compiled["output"]
        assert isinstance(output, dict)
        assert output.get("target") == target


def test_native_pou_creation_and_body_edit_compile(workspace_root: Path) -> None:
    created = create_project("NativePouEdit", str(workspace_root), language="st")
    project = created["path"]
    _select_validation_target(project)
    created_pou = create_pou(
        project, "CalculateValue", "function", "st", True,
        declarations_text="VAR_INPUT\n    value : INT;\nEND_VAR",
        body_text="CalculateValue := value;",
        return_type="INT",
    )
    main = read_pou(project, "main")
    update_pou(
        project, "main", None, main["content_hash"],
        declarations_text="VAR\n    result : INT;\nEND_VAR",
        body_text="result := CalculateValue(1);",
    )
    initial = compile_project(project)
    assert initial["success"], initial
    updated = update_pou(
        project, "CalculateValue", None, created_pou["content_hash"],
        body_text="CalculateValue := value + 1;",
    )
    assert read_pou(project, "CalculateValue")["content_hash"] == updated["content_hash"]
    final = compile_project(project)
    assert final["success"], final


def test_native_referenced_rename_duplicate_and_delete_compile(workspace_root: Path) -> None:
    created = create_project("NativeIdentity", str(workspace_root), language="st")
    project = created["path"]
    _select_validation_target(project)
    source = create_pou(
        project, "OriginalCalc", "function", "st", True,
        declarations_text="VAR_INPUT\n    value : INT;\nEND_VAR",
        body_text="OriginalCalc := value + 1;", return_type="INT",
    )
    main = read_pou(project, "main")
    caller = update_pou(
        project, "main", None, main["content_hash"],
        declarations_text="VAR\n    result : INT;\nEND_VAR",
        body_text="result := OriginalCalc(7);",
    )
    initial = compile_project(project)
    assert initial["success"], initial
    duplicate = duplicate_pou(project, "OriginalCalc", "CopyCalc", source["content_hash"], True)
    duplicated = read_pou(project, "CopyCalc")
    assert duplicated["content_hash"] == duplicate["content_hash"]
    renamed = rename_pou(
        project, "OriginalCalc", "RenamedCalc", source["content_hash"], True,
        {main["path"]: caller["content_hash"]},
    )
    assert read_pou(project, "RenamedCalc")["content_hash"] == renamed["content_hash"]
    assert read_pou(project, "main")["body_text"] == "result := RenamedCalc(7);"
    compiled = compile_project(project)
    assert compiled["success"], compiled
    delete_pou(project, "CopyCalc", duplicated["content_hash"])
    final = compile_project(project)
    assert final["success"], final


def _native_graphical_pou_lifecycle_compiles_and_reopens(workspace_root: Path, language: str) -> None:
    project = create_project(
        f"NativeGraphLifecycle{language.upper()}", str(workspace_root), language="st",
    )["path"]
    _select_validation_target(project)
    declarations = "VAR\n    signal : BOOL;\n    output : BOOL;\nEND_VAR"
    graph = (
        {"rungs": [{"comment": "Auxiliary and CopyAux notes", "elements": [
            {"kind": "contact", "variable": "signal"}, {"kind": "coil", "variable": "output"},
        ]}]}
        if language == "ld" else
        {"nodes": [{"id": "i", "kind": "input-variable", "variable": "signal"},
                   {"id": "o", "kind": "output-variable", "variable": "output"}],
         "edges": [{"source": "i", "source_port": "output-variable",
                    "target": "o", "target_port": "input-variable"}]}
    )
    created = create_pou(project, "Auxiliary", "function-block", language, True,
                         declarations_text=declarations, graph_spec=graph)
    first = compile_project(project)
    assert first["success"], first
    updated = update_pou(project, "Auxiliary", None, created["content_hash"],
                         documentation="Updated graph", graph_spec=graph)
    before = Path(project, f"pous/function-blocks/Auxiliary.{language}").read_bytes()
    with pytest.raises(ToolError, match="changed since"):
        update_pou(project, "Auxiliary", None, created["content_hash"], graph_spec=graph)
    assert Path(project, f"pous/function-blocks/Auxiliary.{language}").read_bytes() == before
    copied = duplicate_pou(project, "Auxiliary", "CopyAux", updated["content_hash"], True)
    renamed = rename_pou(project, "Auxiliary", "RenamedAux", updated["content_hash"], True)
    for name in ("CopyAux", "RenamedAux"):
        reopened = read_pou(project, name)
        assert reopened["body_text"] is not None
        assert json.loads(reopened["body_text"])["name"] == name
        assert reopened["graph"] is not None
    native = inspect_native_project(project, include_model=True)
    assert not native["warnings"], native["warnings"]
    persisted = {pou["name"]: pou for pou in native["model"]["pous"]}
    for name in ("CopyAux", "RenamedAux"):
        assert persisted[name]["body"]["value"]["name"] == name
    compiled = compile_project(project)
    assert compiled["success"], compiled
    assert copied["content_hash"] is not None and renamed["content_hash"] is not None
    delete_pou(project, "CopyAux", copied["content_hash"])
    delete_pou(project, "RenamedAux", renamed["content_hash"])
    final = compile_project(project)
    assert final["success"], final


def test_native_graphical_pou_lifecycle_compiles_and_reopens(workspace_root: Path) -> None:
    for language in ("ld", "fbd"):
        _native_graphical_pou_lifecycle_compiles_and_reopens(workspace_root, language)


def test_native_graphical_function_rename_compiles_and_reopens(workspace_root: Path) -> None:
    root, node = native_bridge._configuration()
    probe = Path(__file__).with_name("native_graph_binding_probe.cjs")
    for language in ("ld", "fbd"):
        project = Path(create_project(f"NativeGraphRename{language.upper()}", str(workspace_root))["path"])
        _select_validation_target(str(project))
        target = create_pou(
            str(project), "EchoProbe", "function", "st", True,
            declarations_text="VAR_INPUT\n    flagIn : BOOL;\nEND_VAR",
            body_text="EchoProbe := flagIn;", return_type="BOOL",
        )
        generated = subprocess.run(
            [node, str(probe), str(root), language, "function", "EchoProbe"],
            cwd=root, env=native_bridge._environment(), capture_output=True,
            encoding="utf-8", timeout=30, check=True,
        )
        path = project / f"pous/programs/GraphCaller.{language}"
        path.write_text(generated.stdout)
        metadata = project / "project.json"
        document = json.loads(metadata.read_text())
        document["data"]["configuration"]["resource"]["instances"][0]["program"] = "GraphCaller"
        metadata.write_text(json.dumps(document))
        initial = compile_project(str(project))
        assert initial["success"], initial
        caller = read_pou(str(project), "GraphCaller")
        before = path.read_bytes()
        renamed = rename_pou(str(project), "EchoProbe", "NewEcho", target["content_hash"], True,
                             {caller["path"]: caller["content_hash"]})
        assert path.read_bytes() == before.replace(b'"EchoProbe"', b'"NewEcho"')
        native = inspect_native_project(str(project), include_model=True)
        assert not native["warnings"], native["warnings"]
        assert {pou["name"] for pou in native["model"]["pous"]} >= {"GraphCaller", "NewEcho"}
        final = compile_project(str(project))
        assert final["success"], final
        assert renamed["content_hash"] is not None
        with pytest.raises(ToolError, match="graphical references"):
            delete_pou(str(project), "NewEcho", renamed["content_hash"])
