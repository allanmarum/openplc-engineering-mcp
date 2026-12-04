"""Project lifecycle: metadata, clone, export, import, and create policy."""

from __future__ import annotations

import base64
import json
import os
import subprocess
import zipfile
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import cli, compiler, lifecycle
from openplc_engineering_mcp.openplc.lifecycle import (
    clone_project,
    create_project,
    export_project,
    import_project,
    update_project_metadata,
)
from openplc_engineering_mcp.openplc.pous import read_pou, update_pou
from openplc_engineering_mcp.openplc.project import validate_project
from openplc_engineering_mcp.openplc.recovery import RECOVERY_RECORD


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
        "openplc_engineering_mcp.openplc.cli.resolve_cli", fake_resolve
    )
    monkeypatch.setattr(
        "openplc_engineering_mcp.openplc.cli.subprocess.Popen", fake_popen
    )

    result = create_project("CliMade", str(workspace_root), project_type="plc-project")
    assert result["name"] == "CliMade"
    assert result["type"] == "plc-project"
    assert Path(result["path"]).is_dir()
    assert calls and calls[0][1] == "create"
    assert "--type" in calls[0]
    assert "plc-project" in calls[0]
    assert "--time=T#20ms" in calls[0]
    assert "--force" in calls[0]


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


def test_create_rejects_cli_option_in_interval(workspace_root: Path) -> None:
    with pytest.raises(ToolError, match="IEC duration"):
        create_project("Demo", str(workspace_root), time_interval="--force")
    assert not list(workspace_root.iterdir())


def test_create_losing_destination_race_preserves_other_project(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = lifecycle.resolve_new_destination

    def competing_create(*args, **kwargs):  # type: ignore[no-untyped-def]
        destination = original(*args, **kwargs)
        destination.mkdir()
        (destination / "keep.txt").write_text("other project", encoding="utf-8")
        return destination

    monkeypatch.setattr(lifecycle, "resolve_new_destination", competing_create)
    with pytest.raises(ToolError, match="Could not create destination"):
        create_project("Demo", str(workspace_root))
    assert (workspace_root / "Demo" / "keep.txt").read_text(encoding="utf-8") == "other project"


def test_failed_create_removes_only_owned_directory(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_create(*args):  # type: ignore[no-untyped-def]
        destination = args[-1]
        assert destination.is_dir()
        (destination / "partial.txt").write_bytes(b"partial")
        raise ToolError("native failure")

    monkeypatch.setattr(lifecycle, "_run_create_cli", fail_create)
    with pytest.raises(ToolError, match="native failure"):
        create_project("Demo", str(workspace_root))
    assert not (workspace_root / "Demo").exists()


def test_library_revision_rejects_stale_library_only_update(workspace_root: Path) -> None:
    project = make_project(workspace_root / "Lib", project_type="plc-library")
    project_raw = (project / "project.json").read_bytes()
    before = validate_project(str(project))["content_hash"]
    assert before is not None
    changed = update_project_metadata(str(project), before, version="1.0.0")
    assert changed["content_hash"] != before
    assert (project / "project.json").read_bytes() == project_raw
    assert validate_project(str(project))["content_hash"] == changed["content_hash"]
    with pytest.raises(ToolError, match="changed since"):
        update_project_metadata(str(project), before, description="stale")
    assert json.loads((project / "library.json").read_bytes())["version"] == "1.0.0"


def test_library_update_rolls_back_first_file_if_second_fails(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = make_project(workspace_root / "Lib", project_type="plc-library")
    before = {name: (project / name).read_bytes() for name in ("project.json", "library.json")}
    revision = validate_project(str(project))["content_hash"]
    assert revision is not None
    replace = os.replace

    def fail_project(source, target):  # type: ignore[no-untyped-def]
        if Path(target).name == "project.json":
            raise OSError("injected replacement failure")
        replace(source, target)

    monkeypatch.setattr(lifecycle.os, "replace", fail_project)
    with pytest.raises(ToolError, match="Could not update project metadata"):
        update_project_metadata(str(project), revision, name="Renamed", version="1.0.0")
    assert {name: (project / name).read_bytes() for name in before} == before
    assert not list(project.glob(".project.json.*"))
    assert not list(project.glob(".library.json.*"))
    assert not (project / RECOVERY_RECORD).exists()


def test_clone_export_exclude_external_parent_symlink(workspace_root: Path) -> None:
    source = make_project(workspace_root / "Source")
    outside = workspace_root / "Outside"
    outside.mkdir()
    (outside / "configuration.json").write_bytes(b"outside")
    try:
        (source / "devices").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    clone = clone_project(str(source), str(workspace_root), name="Clone")
    assert "devices/configuration.json" not in clone["files"]
    archive = workspace_root / "export.zip"
    result = export_project(str(source), str(archive))
    assert "devices/configuration.json" not in result["files"]
    with zipfile.ZipFile(archive) as bundle:
        assert "devices/configuration.json" not in bundle.namelist()


def test_export_losing_destination_race_never_replaces_archive(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = make_project(workspace_root / "Source")
    archive = workspace_root / "export.zip"
    link = os.link

    def competing_export(src, dst):  # type: ignore[no-untyped-def]
        Path(dst).write_bytes(b"other export")
        link(src, dst)

    monkeypatch.setattr(lifecycle.os, "link", competing_export)
    with pytest.raises(ToolError, match="Could not write export archive"):
        export_project(str(source), str(archive))
    assert archive.read_bytes() == b"other export"
    assert not list(workspace_root.glob(".export.zip.*"))


def _make_package(path: Path, extra: dict[str, bytes]) -> None:
    entries = {"project.json": b'{"meta":{"name":"Demo","type":"plc-project"}}', **extra}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(
            ".openplc-mcp-package.json",
            json.dumps({
                "format": "openplc-engineering-mcp/project-package",
                "version": 1,
                "files": list(entries),
            }),
        )
        for name, raw in entries.items():
            bundle.writestr(name, raw)


@pytest.mark.parametrize(
    "extra",
    [
        {"build/ignored.o": b"not engineering"},
        {"notes.txt": b"not engineering"},
        {"pous/programs/main.st": b"a", "pous/programs/MAIN.st": b"b"},
        {"pous/programs/main.st": b"a", "pous/programs/main.st/other.st": b"b"},
        {"pous/programs/./main.st": b"a"},
    ],
)
def test_import_rejects_unrecognized_or_colliding_entries(
    workspace_root: Path, extra: dict[str, bytes],
) -> None:
    archive = workspace_root / "bad.zip"
    _make_package(archive, extra)
    with pytest.raises(ToolError, match="unrecognized|collision|colliding|noncanonical"):
        import_project(str(archive), str(workspace_root))
    assert not (workspace_root / "Demo").exists()


def test_import_checks_manifest_limit_before_reading(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    archive = workspace_root / "bad.zip"
    _make_package(archive, {})
    monkeypatch.setattr(lifecycle, "_MAX_PACKAGE_ENTRY_BYTES", 64)

    def unexpected_read(*args, **kwargs):  # type: ignore[no-untyped-def]
        pytest.fail("oversized manifest was decompressed")

    monkeypatch.setattr(zipfile.ZipFile, "read", unexpected_read)
    with pytest.raises(ToolError, match="entry is too large"):
        import_project(str(archive), str(workspace_root))
    assert not (workspace_root / "Demo").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot represent POSIX file modes")
def test_update_library_metadata_preserves_file_modes(workspace_root: Path) -> None:
    project = make_project(workspace_root / "Lib", project_type="plc-library")
    modes = {"project.json": 0o640, "library.json": 0o664}
    for filename, mode in modes.items():
        (project / filename).chmod(mode)
    revision = validate_project(str(project))["content_hash"]
    assert revision is not None

    update_project_metadata(str(project), revision, name="Renamed", version="1.0.0")

    for filename, mode in modes.items():
        assert (project / filename).stat().st_mode & 0o777 == mode


def test_clone_rejects_destination_inside_source(workspace_root: Path) -> None:
    source = make_project(workspace_root / "Source")
    parent = source / "pous" / "programs"
    before = sorted(source.rglob("*"))

    with pytest.raises(ToolError, match="outside the source project"):
        clone_project(str(source), str(parent), name="Clone")

    assert sorted(source.rglob("*")) == before


@pytest.mark.parametrize("timeout", [True, False])
def test_failed_create_terminates_cli_before_removing_destination(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch, timeout: bool,
) -> None:
    destination = workspace_root / "Demo"
    calls: list[str] = []

    class InterruptedProcess:
        def communicate(self, *, timeout: int) -> tuple[str, str]:
            (destination / "partial.txt").write_bytes(b"partial")
            if timeout_error:
                raise subprocess.TimeoutExpired("openplc-cli", timeout)
            raise OSError("interrupted CLI wait")

        def wait(self, *, timeout: int) -> int:
            assert destination.is_dir()
            calls.append("wait")
            return -9

        def kill(self) -> None:
            assert destination.is_dir()
            calls.append("kill")

    timeout_error = timeout

    def terminate(process: object) -> None:
        assert destination.is_dir()
        calls.append("terminate")

    monkeypatch.setattr(cli, "resolve_cli", lambda: "openplc-cli")
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: InterruptedProcess())
    monkeypatch.setattr(cli, "_terminate_process_tree", terminate)

    if timeout:
        with pytest.raises(ToolError, match="create timed out after 120 seconds"):
            create_project("Demo", str(workspace_root))
    else:
        with pytest.raises(OSError, match="interrupted CLI wait"):
            create_project("Demo", str(workspace_root))

    assert calls == ["terminate", "wait", "kill", "wait"]
    assert not destination.exists()


@pytest.mark.parametrize("escaping_symlink", [False, True])
def test_clone_and_export_reject_missing_library_manifest(
    workspace_root: Path, escaping_symlink: bool,
) -> None:
    source = make_project(workspace_root / "Lib", name="Lib", project_type="plc-library")
    manifest = source / "library.json"
    manifest.unlink()
    if escaping_symlink:
        external = workspace_root / "external.json"
        external.write_text("{}", encoding="utf-8")
        try:
            manifest.symlink_to(external)
        except OSError:
            pytest.skip("symlinks are unavailable")

    clone = workspace_root / "Clone"
    archive = workspace_root / "lib.zip"
    with pytest.raises(ToolError, match="requires a recognized library.json"):
        clone_project(str(source), str(workspace_root), name="Clone")
    with pytest.raises(ToolError, match="requires a recognized library.json"):
        export_project(str(source), str(archive))

    assert not clone.exists()
    assert not archive.exists()


def test_import_rejects_library_package_without_library_manifest(workspace_root: Path) -> None:
    archive = workspace_root / "incomplete.zip"
    _make_package(archive, {"project.json": b'{"meta":{"name":"Lib","type":"plc-library"}}'})

    with pytest.raises(ToolError, match="requires a recognized library.json"):
        import_project(str(archive), str(workspace_root))

    assert not (workspace_root / "Lib").exists()


def test_complete_library_round_trip(workspace_root: Path) -> None:
    source = make_project(workspace_root / "Lib", name="Lib", project_type="plc-library")
    archive = workspace_root / "lib.zip"
    cloned = clone_project(str(source), str(workspace_root), name="Clone")
    exported = export_project(str(source), str(archive))
    imported = import_project(str(archive), str(workspace_root), name="Imported")

    assert "library.json" in exported["files"]
    for result, name in ((cloned, "Clone"), (imported, "Imported")):
        assert result["type"] == "plc-library"
        assert result["name"] == name
        assert "library.json" in result["files"]
        manifest = json.loads((Path(result["path"]) / "library.json").read_bytes())
        assert manifest["name"] == name
        assert manifest["custom"] == {"keep": True}



@pytest.mark.parametrize("operation", ["clone", "export", "import"])
@pytest.mark.parametrize("through_symlink", [False, True])
def test_lifecycle_rejects_unauthorized_source(
    tmp_path: Path, workspace_root: Path, operation: str, through_symlink: bool,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    source = make_project(outside / "Source")
    archive = workspace_root / "valid.zip"
    authorized = make_project(workspace_root / "Authorized")
    export_project(str(authorized), str(archive))
    external_archive = outside / "valid.zip"
    archive.rename(external_archive)
    target = external_archive if operation == "import" else source
    if through_symlink:
        alias = workspace_root / target.name
        try:
            alias.symlink_to(target, target_is_directory=target.is_dir())
        except OSError:
            pytest.skip("symlinks are unavailable")
        target = alias

    with pytest.raises(ToolError, match="authorized workspace root"):
        if operation == "clone":
            clone_project(str(target), str(workspace_root), name="DeniedClone")
        elif operation == "export":
            export_project(str(target), str(workspace_root / "denied.zip"))
        else:
            import_project(str(target), str(workspace_root), name="DeniedImport")
    assert not (workspace_root / "DeniedClone").exists()
    assert not (workspace_root / "denied.zip").exists()
    assert not (workspace_root / "DeniedImport").exists()


def test_failed_metadata_rollback_blocks_operations_until_manual_recovery(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = make_project(workspace_root / "Lib", project_type="plc-library")
    before = {name: (project / name).read_bytes() for name in ("project.json", "library.json")}
    revision = validate_project(str(project))["content_hash"]
    assert revision is not None
    pou = read_pou(str(project), "main")
    other = make_project(workspace_root / "Other")
    other_revision = validate_project(str(other))["content_hash"]
    assert other_revision is not None
    monkeypatch.setitem(compiler._LAST_DIAGNOSTICS, str(project), ["stale"])
    replace = os.replace
    library_writes = 0

    def fail_commit_and_rollback(source: Path, target: Path) -> None:
        nonlocal library_writes
        if target.name == "project.json":
            raise OSError("injected replacement failure")
        if target.name == "library.json":
            library_writes += 1
            if library_writes == 2:
                raise OSError("injected rollback failure")
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle.os, "replace", fail_commit_and_rollback)
        with pytest.raises(ToolError, match="rollback failed; project recovery required"):
            update_project_metadata(str(project), revision, name="Renamed", version="1.0.0")

    marker = project / RECOVERY_RECORD
    assert marker.is_file()
    assert (project / "project.json").read_bytes() == before["project.json"]
    assert (project / "library.json").read_bytes() != before["library.json"]
    record = json.loads(marker.read_bytes())
    assert record["expected_content_hash"] == revision
    assert {
        name: base64.b64decode(raw) for name, raw in record["original_bytes_base64"].items()
    } == before
    assert str(project) not in compiler._LAST_DIAGNOSTICS
    validation = validate_project(str(project))
    assert validation["warnings"] and "recovery required" in validation["warnings"][0]
    assert read_pou(str(project), "main") == pou

    with pytest.raises(ToolError, match="recovery required"):
        update_project_metadata(str(project), validation["content_hash"] or "", name="Unsafe")
    with pytest.raises(ToolError, match="recovery required"):
        update_pou(str(project), "main", pou["content"], pou["content_hash"])
    with pytest.raises(ToolError, match="recovery required"):
        compiler.compile_project(str(project))
    with pytest.raises(ToolError, match="recovery required"):
        compiler.get_diagnostics(str(project))
    with pytest.raises(ToolError, match="recovery required"):
        clone_project(str(project), str(workspace_root), name="DeniedClone")
    with pytest.raises(ToolError, match="recovery required"):
        export_project(str(project), str(workspace_root / "denied.zip"))

    assert not (workspace_root / "DeniedClone").exists()
    assert not (workspace_root / "denied.zip").exists()
    assert update_project_metadata(str(other), other_revision, name="Independent")["name"] == "Independent"

    # A trusted operator restores exact original bytes and removes the guard.
    for name, raw in before.items():
        (project / name).write_bytes(raw)
    assert validate_project(str(project))["content_hash"] == revision
    marker.unlink()
    assert not validate_project(str(project))["warnings"]
    with pytest.raises(ToolError, match="No compilation diagnostics"):
        compiler.get_diagnostics(str(project))
    assert update_project_metadata(str(project), revision, name="Recovered")["name"] == "Recovered"
    assert not marker.exists()


def test_recovery_record_cleanup_failure_blocks_next_operation(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = make_project(workspace_root / "Project")
    revision = validate_project(str(project))["content_hash"]
    assert revision is not None
    unlink = Path.unlink

    def fail_record_cleanup(path: Path, *args, **kwargs):  # type: ignore[no-untyped-def]
        if path.name == RECOVERY_RECORD:
            raise OSError("injected record cleanup failure")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", fail_record_cleanup)
        with pytest.raises(ToolError, match="recovery required: could not clear"):
            update_project_metadata(str(project), revision, name="Committed")
    assert (project / RECOVERY_RECORD).is_file()
    assert validate_project(str(project))["name"] == "Committed"
    with pytest.raises(ToolError, match="recovery required"):
        compiler.compile_project(str(project))



def test_interrupted_metadata_transaction_leaves_recovery_record(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = make_project(workspace_root / "Lib", project_type="plc-library")
    revision = validate_project(str(project))["content_hash"]
    assert revision is not None
    original = (project / "library.json").read_bytes()
    replace = os.replace

    def interrupt_second_replace(source: Path, target: Path) -> None:
        if target.name == "project.json":
            raise KeyboardInterrupt
        replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(lifecycle.os, "replace", interrupt_second_replace)
        with pytest.raises(KeyboardInterrupt):
            update_project_metadata(str(project), revision, name="Interrupted", version="1.0.0")

    marker = project / RECOVERY_RECORD
    assert marker.is_file()
    assert (project / "library.json").read_bytes() != original
    record = json.loads(marker.read_bytes())
    assert base64.b64decode(record["original_bytes_base64"]["library.json"]) == original
    with pytest.raises(ToolError, match="recovery required"):
        compiler.compile_project(str(project))


def test_lifecycle_sources_default_deny_without_roots(
    workspace_root: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = make_project(workspace_root / "Source")
    archive = workspace_root / "source.zip"
    export_project(str(project), str(archive))
    monkeypatch.delenv("OPENPLC_MCP_WORKSPACE_ROOTS")
    with pytest.raises(ToolError, match="No authorized workspace roots"):
        clone_project(str(project), str(workspace_root), name="DeniedClone")
    with pytest.raises(ToolError, match="No authorized workspace roots"):
        export_project(str(project), str(workspace_root / "denied.zip"))
    with pytest.raises(ToolError, match="No authorized workspace roots"):
        import_project(str(archive), str(workspace_root), name="DeniedImport")
