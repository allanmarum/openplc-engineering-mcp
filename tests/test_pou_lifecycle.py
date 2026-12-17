"""Guarded creation and independent source-field updates."""

import hashlib
import json
from pathlib import Path

import pytest
from conftest import copy_native_library, requires_symlinks
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import pou_lifecycle, pou_transaction
from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou, delete_pou, duplicate_pou, rename_pou
from openplc_engineering_mcp.openplc.pou_namespace import library_pool
from openplc_engineering_mcp.openplc.pou_source import split_source
from openplc_engineering_mcp.openplc.pous import PouType, read_pou, update_pou


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    pool = tmp_path / "library-pool"
    pool.mkdir()
    copy_native_library(pool / "standard.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(pool))
    root = tmp_path / "project"
    for folder in ("programs", "functions", "function-blocks"):
        (root / "pous" / folder).mkdir(parents=True)
    (root / "project.json").write_text(
        json.dumps({"meta": {"name": "Lifecycle", "type": "plc-project"}}),
        encoding="utf-8",
    )
    return root


@pytest.mark.parametrize("language", ["st", "il", "ld", "fbd"])
@pytest.mark.parametrize("pou_type", ["program", "function-block", "function"])
def test_create_native_iec_envelope(project: Path, language: str, pou_type: PouType) -> None:
    result = create_pou(
        str(project), "Demo", pou_type, language, True,
        declarations_text="VAR\n    flag : BOOL;\nEND_VAR",
        body_text=None,
        return_type="BOOL" if pou_type == "function" else None,
    )
    read = read_pou(str(project), "Demo")
    assert read["type"] == pou_type
    assert read["language"] == language
    assert result["content_hash"] == read["content_hash"]
    assert "flag : BOOL" in read["content"]
    if language in {"ld", "fbd"}:
        assert read["graph"] is not None


@pytest.mark.parametrize(
    ("language", "body", "replacement"),
    [
        ("st", "flag := TRUE;", "flag := FALSE;"),
        ("il", "LD TRUE\nST flag", "LD FALSE\nST flag"),
        ("python", "def block_loop():\n    return None", "def block_loop():\n    return 1"),
        ("cpp", "void loop() {}", "void loop() { int x = 1; }"),
    ],
)
def test_create_and_update_text_body(
    project: Path, language: str, body: str, replacement: str
) -> None:
    result = create_pou(
        str(project), "Demo", "function-block", language, True,
        declarations_text="VAR\n flag : BOOL;\nEND_VAR",
        body_text=body, documentation="keep me",
    )
    before = read_pou(str(project), "Demo")
    updated = update_pou(str(project), "Demo", None, result["content_hash"], body_text=replacement)
    after = read_pou(str(project), "Demo")
    assert after["body_text"] == replacement
    assert after["documentation"] == "keep me"
    assert updated["content_hash"] == after["content_hash"]
    assert before["content_hash"] != after["content_hash"]
    assert "VAR\n flag : BOOL;\nEND_VAR" in after["content"]


def test_creation_requires_absence_and_refuses_case_collision(project: Path) -> None:
    with pytest.raises(ToolError, match="expected_absent"):
        create_pou(str(project), "Demo", "program", "st", False)
    first = create_pou(str(project), "Demo", "program", "st", True)
    with pytest.raises(ToolError, match="name already exists"):
        create_pou(str(project), "dEmO", "function-block", "il", True)
    assert read_pou(str(project), "Demo")["content_hash"] == first["content_hash"]


def test_creation_and_update_default_deny(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = create_pou(str(project), "Demo", "program", "st", True)
    monkeypatch.delenv("OPENPLC_MCP_WORKSPACE_ROOTS")
    with pytest.raises(ToolError, match="No authorized workspace roots"):
        create_pou(str(project), "Other", "program", "st", True)
    with pytest.raises(ToolError, match="No authorized workspace roots"):
        update_pou(str(project), "Demo", None, first["content_hash"], body_text="x := 1;")


def test_failed_create_does_not_replace_or_leave_staged_file(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_link(*args: object, **kwargs: object) -> None:
        raise OSError("injected link failure")

    before = (project / "project.json").read_bytes()
    monkeypatch.setattr(pou_lifecycle.os, "link", fail_link)
    with pytest.raises(ToolError, match="injected link failure"):
        create_pou(str(project), "Demo", "program", "st", True)
    assert not list((project / "pous" / "programs").iterdir())
    assert (project / "project.json").read_bytes() == before


def test_stale_field_update_does_not_write(project: Path) -> None:
    created = create_pou(str(project), "Demo", "program", "st", True, body_text="x := 1;")
    update_pou(str(project), "Demo", None, created["content_hash"], body_text="x := 2;")
    before = read_pou(str(project), "Demo")["content"]
    with pytest.raises(ToolError, match="changed since it was read"):
        update_pou(str(project), "Demo", None, created["content_hash"], body_text="x := 3;")
    assert read_pou(str(project), "Demo")["content"] == before


@requires_symlinks
def test_symlinked_destination_directory_is_rejected(project: Path, tmp_path: Path) -> None:
    programs = project / "pous" / "programs"
    programs.rmdir()
    outside = tmp_path / "external"
    outside.mkdir()
    programs.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ToolError, match="Symbolic link"):
        create_pou(str(project), "Demo", "program", "st", True)
    assert not list(outside.iterdir())


@pytest.mark.parametrize(
    ("language", "body", "replacement"),
    [
        (
            "cpp",
            'void loop()\n{\n    const char* text = "END_FUNCTION_BLOCK";\n}',
            'void loop()\n{\n    const char* text = "changed";\n}',
        ),
        (
            "python",
            'def block_loop():\n    return "END_FUNCTION_BLOCK"',
            'def block_loop():\n    return "updated"',
        ),
    ],
)
def test_hybrid_create_and_edit_read_back_complete_body(
    project: Path, language: str, body: str, replacement: str
) -> None:
    created = create_pou(
        str(project), "Demo", "function-block", language, True,
        declarations_text="VAR\n flag : BOOL;\nEND_VAR",
        body_text=body,
    )
    before = read_pou(str(project), "Demo")
    assert before["body_text"] == body
    updated = update_pou(str(project), "Demo", None, created["content_hash"], body_text=replacement)
    after = read_pou(str(project), "Demo")
    assert after["body_text"] == replacement
    assert after["content_hash"] == updated["content_hash"]


def test_invalid_nested_signature_leaves_existing_source_unchanged(project: Path) -> None:
    created = create_pou(str(project), "Demo", "program", "st", True, body_text="x := 1;")
    before = read_pou(str(project), "Demo")
    with pytest.raises(ToolError, match="missing END_VAR"):
        update_pou(
            str(project), "Demo", None, created["content_hash"],
            declarations_text="VAR\n x : INT;\nVAR_INPUT\n y : INT;\nEND_VAR",
        )
    assert read_pou(str(project), "Demo") == before


def test_create_requires_trusted_library_namespace(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENPLC_MCP_LIBRARY_ROOTS")
    with pytest.raises(ToolError, match="Native library namespace unavailable"):
        create_pou(str(project), "Demo", "program", "st", True)
    assert not list((project / "pous" / "programs").iterdir())


def test_create_rejects_installed_library_symbol(project: Path) -> None:
    # OSCAT has non-keyword callables, unlike many IEC-standard names.
    pool = project.parent / "library-pool"
    copy_native_library(pool / "oscat.stlib", "oscat-basic.stlib")
    archive = library_pool().archives[str(pool / "oscat.stlib")]
    for name, _ in archive.pous:
        try:
            invoke_native("pou_identity", name, language="st", kind="function-block")
        except ToolError:
            continue
        with pytest.raises(ToolError, match="native library symbol"):
            create_pou(str(project), name.lower(), "function-block", "st", True)
        return
    pytest.fail("Pinned optional archive has no legal non-keyword callable to probe")


def test_create_rejects_native_gvl_backing_type_name(project: Path) -> None:
    metadata = project / "project.json"
    document = json.loads(metadata.read_text())
    document["data"] = {"globalVariableLists": [{"name": "Plant", "variables": []}]}
    metadata.write_text(json.dumps(document))
    with pytest.raises(ToolError, match="type name of global variable list"):
        create_pou(str(project), "plant_type", "program", "st", True)
    assert not list((project / "pous" / "programs").iterdir())


def test_create_rejects_ambiguous_active_library(project: Path) -> None:
    pool = project.parent / "library-pool"
    archive = next(iter(library_pool().archives.values()))
    copy_native_library(pool / "duplicate.stlib")
    metadata = project / "project.json"
    document = json.loads(metadata.read_text())
    document["data"] = {"libraries": [{"name": archive.name, "version": archive.version}]}
    metadata.write_text(json.dumps(document))
    with pytest.raises(ToolError, match="missing or ambiguous active library"):
        create_pou(str(project), "Demo", "program", "st", True)


def test_create_rejects_multiple_active_library_versions(project: Path) -> None:
    pool = project.parent / "library-pool"
    archive = next(iter(library_pool().archives.values()))
    alternate = json.loads((pool / "standard.stlib").read_text(encoding="utf-8"))
    alternate["manifest"]["version"] = "999.0.0"
    (pool / "alternate.stlib").write_text(json.dumps(alternate), encoding="utf-8")
    metadata = project / "project.json"
    document = json.loads(metadata.read_text())
    document["data"] = {"libraries": [{"name": archive.name, "version": archive.version}]}
    metadata.write_text(json.dumps(document))
    with pytest.raises(ToolError, match="missing or ambiguous active library"):
        create_pou(str(project), "Demo", "program", "st", True)
    assert not list((project / "pous" / "programs").iterdir())


def test_create_rejects_active_library_version_mismatch(project: Path) -> None:
    archive = next(iter(library_pool().archives.values()))
    metadata = project / "project.json"
    document = json.loads(metadata.read_text())
    document["data"] = {"libraries": [{"name": archive.name, "version": "999.0.0"}]}
    metadata.write_text(json.dumps(document))
    with pytest.raises(ToolError, match="missing or ambiguous active library"):
        create_pou(str(project), "Demo", "program", "st", True)
    assert not list((project / "pous" / "programs").iterdir())


def test_create_accepts_unique_native_active_library(project: Path) -> None:
    archive = next(iter(library_pool().archives.values()))
    metadata = project / "project.json"
    document = json.loads(metadata.read_text())
    document["data"] = {"libraries": [{"name": archive.name, "version": archive.version}]}
    metadata.write_text(json.dumps(document))
    assert create_pou(str(project), "Demo", "program", "st", True)["name"] == "Demo"


def test_create_rejects_invalid_native_archive(project: Path) -> None:
    invalid = project.parent / "library-pool" / "invalid.stlib"
    invalid.write_text(json.dumps({"manifest": {"name": "bad", "version": "1", "functions": [None]}}))
    with pytest.raises(ToolError, match="Invalid native library archive"):
        create_pou(str(project), "Demo", "program", "st", True)
    assert not list((project / "pous" / "programs").iterdir())


def test_create_rejects_hmi_and_ethercat_names(project: Path) -> None:
    hmi = project / "hmi"
    hmi.mkdir()
    (hmi / "Panel.st").write_text("FUNCTION_BLOCK Panel\nEND_FUNCTION_BLOCK", encoding="utf-8")
    remotes = project / "devices" / "remote"
    remotes.mkdir(parents=True)
    (remotes / "Bus.json").write_text(
        json.dumps({"name": "Bus", "ethercatConfig": {"devices": [{"name": "Drive"}]}}),
        encoding="utf-8",
    )
    for name in ("panel", "bus", "drive"):
        with pytest.raises(ToolError, match="native workspace element"):
            create_pou(str(project), name, "program", "st", True)


def test_create_rejects_missing_active_library(project: Path) -> None:
    metadata = project / "project.json"
    document = json.loads(metadata.read_text())
    document["data"] = {"libraries": [{"name": "missing"}]}
    metadata.write_text(json.dumps(document))
    with pytest.raises(ToolError, match="missing active library"):
        create_pou(str(project), "Demo", "program", "st", True)


def _revision(raw: bytes) -> str:
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def test_duplicate_function_rewrites_only_implicit_return_identity(project: Path) -> None:
    result = create_pou(
        str(project), "Calculate", "function", "st", True,
        declarations_text="VAR_INPUT\n    value : INT;\nEND_VAR",
        body_text="Calculate := value + 1;", return_type="INT", documentation="Calculate docs",
    )
    original = read_pou(str(project), "Calculate")
    duplicate = duplicate_pou(str(project), "Calculate", "CopyCalc", result["content_hash"], True)
    after = read_pou(str(project), "CopyCalc")
    assert after["body_text"] == "CopyCalc := value + 1;"
    assert after["documentation"] == "Calculate docs"
    assert after["content_hash"] == duplicate["content_hash"]
    assert read_pou(str(project), "Calculate") == original
    assert len(duplicate["affected_files"]) == 1


@pytest.mark.parametrize("language", ["st", "il", "ld", "fbd", "python", "cpp"])
def test_duplicate_all_native_representations(project: Path, language: str) -> None:
    created = create_pou(
        str(project), "OriginalBlock", "function-block", language, True,
        declarations_text="VAR\n flag : BOOL;\nEND_VAR",
    )
    result = duplicate_pou(str(project), "OriginalBlock", "OtherBlock", created["content_hash"], True)
    original = read_pou(str(project), "OriginalBlock")
    copied = read_pou(str(project), "OtherBlock")
    assert original["content_hash"] == created["content_hash"]
    assert copied["content_hash"] == result["content_hash"]
    assert copied["language"] == language
    assert copied["content"] == original["content"].replace("OriginalBlock", "OtherBlock")


@pytest.mark.parametrize("language", ["ld", "fbd"])
def test_graphical_lifecycle_keeps_rung_comments_and_graph_bytes(project: Path, language: str) -> None:
    created = create_pou(str(project), "OriginalBlock", "function-block", language, True,
                         declarations_text="VAR\n done : BOOL;\nEND_VAR")
    path = project / f"pous/function-blocks/OriginalBlock.{language}"
    envelope = split_source(path.read_text(), "function-block", "OriginalBlock", language)
    body = json.loads(envelope.body)
    if language == "ld":
        spec = {"rungs": [{"comment": "OriginalBlock and OtherBlock notes",
                           "elements": [{"kind": "coil", "variable": "done"}]}]}
        updated = update_pou(str(project), "OriginalBlock", None, created["content_hash"], graph_spec=spec)
        revision = updated["content_hash"]
    else:
        body["rung"]["comment"] = "OriginalBlock and OtherBlock notes"
        path.write_text(envelope.documentation + envelope.header + envelope.declarations
                        + "\n" + json.dumps(body) + "\n" + envelope.terminal)
        revision = read_pou(str(project), "OriginalBlock")["content_hash"]
    before = path.read_bytes()
    copied = duplicate_pou(str(project), "OriginalBlock", "OtherBlock", revision, True)
    copy = read_pou(str(project), "OtherBlock")
    assert copy["content_hash"] == copied["content_hash"]
    assert copy["body_text"] is not None
    assert "OriginalBlock and OtherBlock notes" in copy["body_text"]
    assert path.read_bytes() == before
    renamed = rename_pou(str(project), "OriginalBlock", "RenamedBlock", revision, True)
    reopened = read_pou(str(project), "RenamedBlock")
    assert reopened["content_hash"] == renamed["content_hash"]
    assert reopened["body_text"] is not None
    assert json.loads(reopened["body_text"])["name"] == "RenamedBlock"
    assert "OriginalBlock and OtherBlock notes" in reopened["body_text"]


@pytest.mark.parametrize("language", ["ld", "fbd"])
@pytest.mark.parametrize("candidate", ["OriginalBlock", "OtherBlock"])
def test_graphical_lifecycle_rejects_unclassified_or_captured_names(
    project: Path, language: str, candidate: str,
) -> None:
    create_pou(str(project), "OriginalBlock", "function-block", language, True)
    path = project / f"pous/function-blocks/OriginalBlock.{language}"
    envelope = split_source(path.read_text(), "function-block", "OriginalBlock", language)
    body = json.loads(envelope.body)
    body["unknownExtension"] = {"value": candidate}
    path.write_text(envelope.documentation + envelope.header + envelope.declarations
                    + "\n" + json.dumps(body) + "\n" + envelope.terminal)
    revision = read_pou(str(project), "OriginalBlock")["content_hash"]
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    with pytest.raises(ToolError, match="unresolved self reference|capture an existing name"):
        duplicate_pou(str(project), "OriginalBlock", "OtherBlock", revision, True)
    with pytest.raises(ToolError, match="unresolved self reference|capture an existing name"):
        rename_pou(str(project), "OriginalBlock", "OtherBlock", revision, True)
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


@pytest.mark.parametrize("language", ["ld", "fbd"])
def test_graphical_lifecycle_stale_revision_and_failed_transaction_keep_project_bytes(
    project: Path, language: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = create_pou(str(project), "OriginalBlock", "function-block", language, True)
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    stale = "sha256:" + "0" * 64
    with pytest.raises(ToolError, match="changed since"):
        duplicate_pou(str(project), "OriginalBlock", "CopyBlock", stale, True)
    with pytest.raises(ToolError, match="changed since"):
        rename_pou(str(project), "OriginalBlock", "NewBlock", stale, True)
    with pytest.raises(ToolError, match="changed since"):
        delete_pou(str(project), "OriginalBlock", stale)
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before

    publish = pou_transaction._publish
    count = 0

    def fail_second(target: Path, expected: bytes | None, staged: Path | None) -> None:
        nonlocal count
        count += 1
        if count == 2:
            raise OSError("injected publication failure")
        publish(target, expected, staged)

    monkeypatch.setattr(pou_transaction, "_publish", fail_second)
    with pytest.raises(ToolError, match="injected publication failure"):
        rename_pou(str(project), "OriginalBlock", "NewBlock", created["content_hash"], True)
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_rename_referenced_function_requires_exact_caller_revision(project: Path) -> None:
    fn = create_pou(str(project), "Compute", "function", "st", True, return_type="INT",
                    body_text="Compute := 7;")
    caller = create_pou(str(project), "Caller", "program", "st", True,
                        declarations_text="VAR\n result : INT;\nEND_VAR", body_text="result := Compute();")
    path = "pous/programs/Caller.st"
    before = (project / path).read_bytes()
    with pytest.raises(ToolError, match="expected_reference_hashes"):
        rename_pou(str(project), "Compute", "ComputeNew", fn["content_hash"], True)
    assert (project / path).read_bytes() == before
    result = rename_pou(str(project), "Compute", "ComputeNew", fn["content_hash"], True,
                        {path: caller["content_hash"]})
    assert not (project / "pous/functions/Compute.st").exists()
    assert (project / path).read_bytes() == before.replace(b"Compute", b"ComputeNew")
    assert read_pou(str(project), "ComputeNew")["body_text"] == "ComputeNew := 7;"
    assert len(result["affected_files"]) == 3


def test_rename_program_preserves_metadata_bytes(project: Path) -> None:
    result = create_pou(str(project), "OldProgram", "program", "st", True)
    metadata = (
        b'{ "meta": {"name":"Lifecycle", "type":"plc-project"},\n'
        b' "data": {"configuration":{"resource":{"tasks": [],"instances":['
        b'{"name":"Instance1", "task":"Cycle", "program" : "OldProgram", "custom": 9}]}}}, "other":true }\n'
    )
    (project / "project.json").write_bytes(metadata)
    with pytest.raises(ToolError, match="expected_reference_hashes"):
        rename_pou(str(project), "OldProgram", "NewProgram", result["content_hash"], True)
    rename_pou(
        str(project), "OldProgram", "NewProgram", result["content_hash"], True,
        {"project.json": _revision(metadata)},
    )
    assert (project / "project.json").read_bytes() == metadata.replace(b"OldProgram", b"NewProgram")


def test_rename_function_block_type_declaration(project: Path) -> None:
    created = create_pou(str(project), "MotorBlock", "function-block", "st", True)
    caller = create_pou(
        str(project), "Caller", "program", "st", True,
        declarations_text="VAR\n    motor : MotorBlock;\nEND_VAR", body_text="motor();",
    )
    path = "pous/programs/Caller.st"
    before = (project / path).read_bytes()
    with pytest.raises(ToolError, match="referenced by"):
        delete_pou(str(project), "MotorBlock", created["content_hash"])
    assert (project / path).read_bytes() == before
    rename_pou(str(project), "MotorBlock", "DriveBlock", created["content_hash"], True,
               {path: caller["content_hash"]})
    assert (project / path).read_bytes() == before.replace(b"MotorBlock", b"DriveBlock")


def test_delete_referenced_then_unreferenced_pou(project: Path) -> None:
    fn = create_pou(str(project), "Compute", "function", "st", True, return_type="INT",
                    body_text="Compute := 7;")
    caller = create_pou(str(project), "Caller", "program", "st", True,
                        declarations_text="VAR\n result : INT;\nEND_VAR", body_text="result := Compute();")
    with pytest.raises(ToolError, match="referenced by POU Caller"):
        delete_pou(str(project), "Compute", fn["content_hash"])
    update_pou(str(project), "Caller", None, caller["content_hash"], body_text="result := 0;")
    result = delete_pou(str(project), "Compute", fn["content_hash"])
    assert result["content_hash"] is None
    assert result["affected_files"][0]["after_hash"] is None
    assert not (project / "pous/functions/Compute.st").exists()


def test_incomplete_binding_never_authorizes_call_rewrite_or_delete(
    project: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openplc_engineering_mcp.openplc import references
    from openplc_engineering_mcp.openplc.native_project import NativeCallEvidence

    fn = create_pou(str(project), "Compute", "function", "st", True, return_type="INT",
                    body_text="Compute := 7;")
    caller = create_pou(str(project), "Caller", "program", "st", True,
                        declarations_text="VAR\n result : INT;\nEND_VAR", body_text="result := Compute();")
    before = {p: p.read_bytes() for p in project.rglob("*") if p.is_file()}
    monkeypatch.setattr(references, "inspect_native_call_sites", lambda _: NativeCallEvidence(
        None, frozenset(), "incomplete: injected failure",
    ))
    with pytest.raises(ToolError, match="unresolved or ambiguous reference"):
        rename_pou(str(project), "Compute", "ComputeNew", fn["content_hash"], True,
                   {"pous/programs/Caller.st": caller["content_hash"]})
    with pytest.raises(ToolError, match="referenced by POU Caller"):
        delete_pou(str(project), "Compute", fn["content_hash"])
    assert {p: p.read_bytes() for p in project.rglob("*") if p.is_file()} == before


def test_refactor_rejects_opaque_host_language_even_without_name(project: Path) -> None:
    target = create_pou(str(project), "Compute", "function", "st", True, return_type="INT",
                        body_text="Compute := 7;")
    create_pou(str(project), "Hybrid", "function-block", "python", True, body_text="def block_loop(): pass")
    with pytest.raises(ToolError, match="dynamic host-language references"):
        delete_pou(str(project), "Compute", target["content_hash"])
    with pytest.raises(ToolError, match="dynamic host-language references"):
        rename_pou(str(project), "Compute", "Renamed", target["content_hash"], True)


def test_refactor_stale_hash_and_collision_do_not_write(project: Path) -> None:
    created = create_pou(str(project), "OriginalBlock", "function-block", "st", True)
    create_pou(str(project), "Taken", "program", "st", True)
    with pytest.raises(ToolError, match="changed since it was read"):
        duplicate_pou(str(project), "OriginalBlock", "OtherBlock", "sha256:" + "0" * 64, True)
    with pytest.raises(ToolError, match="name already exists"):
        rename_pou(str(project), "OriginalBlock", "tAkEn", created["content_hash"], True)
    assert read_pou(str(project), "OriginalBlock")["content_hash"] == created["content_hash"]


def test_native_creation_rejects_reserved_pou_name(project: Path) -> None:
    with pytest.raises(ToolError, match="reserved word"):
        create_pou(str(project), "IF", "program", "st", True)
    assert not list((project / "pous/programs").iterdir())


def test_native_creation_and_signature_edit_reject_invalid_declarations(project: Path) -> None:
    invalid = "VAR_EXTERNAL\n    sharedValue : INT := 1;\nEND_VAR"
    with pytest.raises(ToolError, match="Initial Value"):
        create_pou(str(project), "Demo", "program", "st", True, declarations_text=invalid)
    assert not list((project / "pous/programs").iterdir())
    created = create_pou(str(project), "Demo", "program", "st", True)
    before = read_pou(str(project), "Demo")
    with pytest.raises(ToolError, match="Initial Value"):
        update_pou(str(project), "Demo", None, created["content_hash"], declarations_text=invalid)
    assert read_pou(str(project), "Demo") == before
