"""Project lifecycle: metadata, clone, export, import, and create policy."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.lifecycle import (
    clone_project,
    create_project,
    export_project,
    import_project,
    update_project_metadata,
)
from openplc_engineering_mcp.openplc.project import validate_project


def make_project(root: Path, *, name: str = "Example", project_type: str = "plc-project") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "project.json").write_text(
        json.dumps(
            {
                "meta": {"name": name, "type": project_type},
                "data": {
                    "pous": [],
                    "dataTypes": [],
                    "libraries": [],
                    "configuration": {
                        "resource": {
                            "tasks": [
                                {
                                    "name": "task0",
                                    "triggering": "Cyclic",
                                    "interval": "T#20ms",
                                    "priority": 1,
                                }
                            ],
                            "instances": [{"name": "instance0", "program": "main", "task": "task0"}],
                            "globalVariables": [],
                        }
                    },
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    pou = root / "pous" / "programs" / "main.st"
    pou.parent.mkdir(parents=True, exist_ok=True)
    pou.write_bytes(b"PROGRAM main\nEND_PROGRAM\n")
    if project_type == "plc-library":
        (root / "library.json").write_text(
            json.dumps(
                {
                    "name": name,
                    "displayName": name,
                    "version": "0.1.0",
                    "namespace": "example",
                    "description": "",
                    "custom": {"keep": True},
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
    return root


@pytest.fixture
def workspace_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(root))
    return root


def test_create_project_rejects_outside_workspace(tmp_path: Path, workspace_root: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ToolError, match="authorized workspace root"):
        create_project("Demo", str(outside))


def test_create_project_rejects_existing_destination(workspace_root: Path) -> None:
    (workspace_root / "Demo").mkdir()
    with pytest.raises(ToolError, match="already exists"):
        create_project("Demo", str(workspace_root))


def test_create_project_rejects_invalid_name(workspace_root: Path) -> None:
    with pytest.raises(ToolError, match="Invalid project name"):
        create_project("../evil", str(workspace_root))


def test_create_project_via_fake_cli(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Create uses the official CLI argv and persists the CLI-produced tree."""

    calls: list[list[str]] = []

    def fake_resolve() -> str:
        return "openplc-cli"

    def fake_popen(command, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(command))
        parent = Path(command[command.index("--path") + 1])
        name = command[2]
        project_type = command[command.index("--type") + 1]
        dest = parent / name
        make_project(dest, name=name, project_type=project_type)

        class Proc:
            returncode = 0

            def communicate(self, timeout=None):  # type: ignore[no-untyped-def]
                return ("", "")

        return Proc()

    monkeypatch.setattr(
        "openplc_engineering_mcp.openplc.lifecycle._resolve_cli", fake_resolve
    )
    monkeypatch.setattr(
        "openplc_engineering_mcp.openplc.lifecycle.subprocess.Popen", fake_popen
    )

    result = create_project("CliMade", str(workspace_root), project_type="plc-project")
    assert result["name"] == "CliMade"
    assert result["type"] == "plc-project"
    assert Path(result["path"]).is_dir()
    assert calls and calls[0][1] == "create"
    assert "--type" in calls[0]
    assert "plc-project" in calls[0]


def test_update_project_metadata_name_and_stale_hash(
    workspace_root: Path,
) -> None:
    project = make_project(workspace_root / "Example")
    validated = validate_project(str(project))
    assert validated["content_hash"] is not None

    result = update_project_metadata(
        str(project),
        validated["content_hash"],
        name="Renamed",
    )
    assert result["name"] == "Renamed"
    assert result["content_hash"] != validated["content_hash"]
    meta = json.loads((project / "project.json").read_text(encoding="utf-8"))
    assert meta["meta"]["name"] == "Renamed"
    assert meta["meta"]["type"] == "plc-project"

    with pytest.raises(ToolError, match="changed since it was read"):
        update_project_metadata(str(project), validated["content_hash"], name="Again")


def test_update_project_metadata_rejects_version_on_project(workspace_root: Path) -> None:
    project = make_project(workspace_root / "Example")
    validated = validate_project(str(project))
    with pytest.raises(ToolError, match="plc-library"):
        update_project_metadata(
            str(project),
            validated["content_hash"] or "",
            version="1.2.3",
        )


def test_update_library_metadata_preserves_unknown_keys(workspace_root: Path) -> None:
    project = make_project(workspace_root / "Lib", project_type="plc-library")
    validated = validate_project(str(project))
    result = update_project_metadata(
        str(project),
        validated["content_hash"] or "",
        version="0.2.0",
        description="Sensor toolkit",
        name="Lib",
    )
    assert result["library"] is not None
    manifest = json.loads((project / "library.json").read_text(encoding="utf-8"))
    assert manifest["version"] == "0.2.0"
    assert manifest["description"] == "Sensor toolkit"
    assert manifest["custom"] == {"keep": True}


def test_clone_export_import_round_trip(workspace_root: Path) -> None:
    source = make_project(workspace_root / "Source")
    # Non-recognized sidecar and build output must not travel.
    (source / "build").mkdir()
    (source / "build" / "artifact.o").write_bytes(b"binary")
    (source / "notes.txt").write_text("scratch", encoding="utf-8")

    clone = clone_project(str(source), str(workspace_root), name="Clone")
    assert Path(clone["path"]).name == "Clone"
    clone_root = Path(clone["path"])
    assert (clone_root / "build").exists() is False
    assert (clone_root / "notes.txt").exists() is False
    assert (clone_root / "pous" / "programs" / "main.st").read_bytes() == (
        source / "pous" / "programs" / "main.st"
    ).read_bytes()
    meta = json.loads((clone_root / "project.json").read_text(encoding="utf-8"))
    assert meta["meta"]["name"] == "Clone"

    archive = workspace_root / "export.zip"
    exported = export_project(str(source), str(archive))
    assert archive.is_file()
    assert "pous/programs/main.st" in exported["files"]
    assert "notes.txt" not in exported["files"]

    imported = import_project(str(archive), str(workspace_root), name="Imported")
    imported_root = Path(imported["path"])
    assert (imported_root / "pous" / "programs" / "main.st").read_bytes() == (
        source / "pous" / "programs" / "main.st"
    ).read_bytes()
    assert not (imported_root / "build").exists()


def test_export_rejects_existing_archive(workspace_root: Path) -> None:
    source = make_project(workspace_root / "Source")
    archive = workspace_root / "exists.zip"
    archive.write_bytes(b"preexisting")
    with pytest.raises(ToolError, match="already exists"):
        export_project(str(source), str(archive))
    assert archive.read_bytes() == b"preexisting"


def test_import_rejects_traversal_package(workspace_root: Path) -> None:
    bad = workspace_root / "evil.zip"
    with zipfile.ZipFile(bad, "w") as bundle:
        bundle.writestr(
            ".openplc-mcp-package.json",
            json.dumps(
                {
                    "format": "openplc-engineering-mcp/project-package",
                    "version": 1,
                    "files": ["project.json", "../escape.txt"],
                }
            ),
        )
        bundle.writestr("project.json", json.dumps({"meta": {"name": "X", "type": "plc-project"}}))
        bundle.writestr("../escape.txt", "nope")
    with pytest.raises(ToolError, match="escapes|absolute|manifest"):
        import_project(str(bad), str(workspace_root))


def test_import_rejects_missing_manifest(workspace_root: Path) -> None:
    bad = workspace_root / "nomanifest.zip"
    with zipfile.ZipFile(bad, "w") as bundle:
        bundle.writestr("project.json", json.dumps({"meta": {"name": "X", "type": "plc-project"}}))
    with pytest.raises(ToolError, match="manifest"):
        import_project(str(bad), str(workspace_root))


def test_import_rejects_unsupported_format(workspace_root: Path) -> None:
    bad = workspace_root / "wrongformat.zip"
    with zipfile.ZipFile(bad, "w") as bundle:
        bundle.writestr(
            ".openplc-mcp-package.json",
            json.dumps({"format": "something-else", "version": 1, "files": ["project.json"]}),
        )
        bundle.writestr("project.json", json.dumps({"meta": {"name": "X", "type": "plc-project"}}))
    with pytest.raises(ToolError, match="format"):
        import_project(str(bad), str(workspace_root))


def test_clone_rejects_existing_destination(workspace_root: Path) -> None:
    source = make_project(workspace_root / "Source")
    (workspace_root / "Clone").mkdir()
    with pytest.raises(ToolError, match="already exists"):
        clone_project(str(source), str(workspace_root), name="Clone")
