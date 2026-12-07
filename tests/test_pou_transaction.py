"""Transaction failure injection: exact rollback, no clobber and recovery guard."""

import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import pou_transaction
from openplc_engineering_mcp.openplc.pou_transaction import FileChange, commit_pou_changes
from openplc_engineering_mcp.openplc.recovery import RECOVERY_RECORD, require_recovered

_OLD = "pous/programs/Old.st"
_NEW = "pous/programs/New.st"
_CALLER = "pous/programs/Caller.st"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    (tmp_path / "pous" / "programs").mkdir(parents=True)
    (tmp_path / "project.json").write_text(json.dumps({"meta": {"name": "P", "type": "plc-project"}}))
    (tmp_path / _OLD).write_bytes(b"PROGRAM Old\nEND_PROGRAM\n")
    (tmp_path / _CALLER).write_bytes(b"PROGRAM Caller\nEND_PROGRAM\n")
    return tmp_path


def snapshot(project: Path) -> dict[str, bytes]:
    return {
        path.relative_to(project).as_posix(): path.read_bytes()
        for path in [project / "project.json", *project.glob("pous/**/*.st")]
    }


def plan(before: dict[str, bytes]) -> list[FileChange]:
    return [
        FileChange(_NEW, None, b"PROGRAM New\nEND_PROGRAM\n", 0o600),
        FileChange(_CALLER, before[_CALLER], b"PROGRAM Caller\n(* edited *)\nEND_PROGRAM\n", 0o600),
        FileChange(_OLD, before[_OLD], None, 0o600),
    ]


def _run(project: Path, before: dict[str, bytes]) -> None:
    commit_pou_changes(project, before, plan(before), lambda: snapshot(project), lambda: None)


def test_commit_pou_changes(project: Path) -> None:
    before = snapshot(project)
    _run(project, before)
    assert not (project / _OLD).exists()
    assert (project / _NEW).read_bytes() == plan(before)[0].after
    assert (project / _CALLER).read_bytes() == plan(before)[1].after
    assert (project / "project.json").read_bytes() == before["project.json"]
    assert not (project / RECOVERY_RECORD).exists()


@pytest.mark.parametrize("fail_at", [1, 2, 3])
def test_mid_transaction_failure_restores_exact_bytes(
    project: Path, monkeypatch: pytest.MonkeyPatch, fail_at: int
) -> None:
    before = snapshot(project)
    original = pou_transaction._publish
    count = 0

    def fail(target: Path, expected: bytes | None, staged: Path | None) -> None:
        nonlocal count
        count += 1
        if count == fail_at:
            raise OSError("injected publication failure")
        original(target, expected, staged)

    monkeypatch.setattr(pou_transaction, "_publish", fail)
    with pytest.raises(ToolError, match="injected publication failure"):
        _run(project, before)
    assert snapshot(project) == before
    assert not (project / RECOVERY_RECORD).exists()
    assert not list(project.glob("pous/**/*.tmp"))


def test_failed_rollback_retains_record_and_blocks_writes(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = snapshot(project)
    original = pou_transaction._publish
    count = 0

    def fail(target: Path, expected: bytes | None, staged: Path | None) -> None:
        nonlocal count
        count += 1
        if count >= 2:
            raise OSError("injected failure")
        original(target, expected, staged)

    monkeypatch.setattr(pou_transaction, "_publish", fail)
    with pytest.raises(ToolError, match="rollback failed; project recovery required"):
        _run(project, before)
    record = json.loads((project / RECOVERY_RECORD).read_text())
    assert record["version"] == 2
    assert record["changes"][_NEW]["before_base64"] is None
    assert record["changes"][_OLD]["before_base64"] is not None
    with pytest.raises(ToolError, match="Project recovery required"):
        require_recovered(project)
    with pytest.raises(ToolError, match="Project recovery required"):
        _run(project, before)


def test_stale_snapshot_rejects_before_publication(project: Path) -> None:
    before = snapshot(project)
    (project / _CALLER).write_bytes(b"external modification")
    with pytest.raises(ToolError, match="changed"):
        _run(project, before)
    assert not (project / _NEW).exists()
    assert (project / _CALLER).read_bytes() == b"external modification"
    assert not (project / RECOVERY_RECORD).exists()
