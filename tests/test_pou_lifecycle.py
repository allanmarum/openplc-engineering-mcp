"""Guarded creation and independent source-field updates."""

import json
from pathlib import Path

import pytest
from conftest import requires_symlinks
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import pou_lifecycle
from openplc_engineering_mcp.openplc.pou_lifecycle import create_pou
from openplc_engineering_mcp.openplc.pous import PouType, read_pou, update_pou


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    pool = tmp_path / "library-pool"
    pool.mkdir()
    (pool / "standard.stlib").write_text(json.dumps({
        "manifest": {"name": "standard", "functions": [{"name": "LibraryFunction"}],
                     "functionBlocks": [], "types": []}
    }), encoding="utf-8")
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
    with pytest.raises(ToolError, match="native library symbol"):
        create_pou(str(project), "libraryFUNCTION", "function-block", "st", True)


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
