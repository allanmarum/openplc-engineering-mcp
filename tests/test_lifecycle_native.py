"""Native openplc-cli create/compile evidence when the real CLI is available."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from openplc_engineering_mcp.openplc.compiler import compile_project
from openplc_engineering_mcp.openplc.lifecycle import (
    clone_project,
    create_project,
    export_project,
    import_project,
    update_project_metadata,
)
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
