"""Authorized workspace root policy tests."""

from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import workspace


def test_unconfigured_roots_default_deny(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(workspace._WORKSPACE_ROOTS_ENV, raising=False)
    with pytest.raises(ToolError, match="No authorized workspace roots"):
        workspace.require_authorized_roots()


def test_relative_root_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(workspace._WORKSPACE_ROOTS_ENV, "relative/path")
    with pytest.raises(ToolError, match="absolute"):
        workspace.authorized_roots()


def test_resolve_new_destination_requires_existing_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(workspace._WORKSPACE_ROOTS_ENV, str(tmp_path))
    missing = tmp_path / "missing-parent"
    with pytest.raises(ToolError, match="does not exist"):
        workspace.resolve_new_destination(str(missing), "Demo", label="create destination")


def test_resolve_new_destination_rejects_existing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(workspace._WORKSPACE_ROOTS_ENV, str(tmp_path))
    (tmp_path / "Demo").mkdir()
    with pytest.raises(ToolError, match="already exists"):
        workspace.resolve_new_destination(str(tmp_path), "Demo", label="create destination")


def test_resolve_new_destination_rejects_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv(workspace._WORKSPACE_ROOTS_ENV, str(root))
    with pytest.raises(ToolError, match="authorized workspace root"):
        workspace.resolve_new_destination(str(outside), "Demo", label="create destination")


def test_validate_project_name_rejects_unsafe(tmp_path: Path) -> None:
    for bad in ("", "  ", "..", ".", "a/b", "a\\b", "-lead", "x" * 65):
        with pytest.raises(ToolError):
            workspace.validate_project_name(bad)
    assert workspace.validate_project_name(" Demo_1 ") == "Demo_1"


def test_resolve_new_file_destination(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.setenv(workspace._WORKSPACE_ROOTS_ENV, str(root))
    target = workspace.resolve_new_file_destination(str(root / "out.zip"), label="export archive")
    assert target == root / "out.zip"
    target.write_bytes(b"x")
    with pytest.raises(ToolError, match="already exists"):
        workspace.resolve_new_file_destination(str(root / "out.zip"), label="export archive")


def test_resolve_new_file_destination_rejects_dangling_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(workspace._WORKSPACE_ROOTS_ENV, str(tmp_path))
    target = tmp_path / "missing.zip"
    alias = tmp_path / "export.zip"
    try:
        alias.symlink_to(target)
    except OSError:
        pytest.skip("symlinks are unavailable")

    with pytest.raises(ToolError, match="already exists"):
        workspace.resolve_new_file_destination(str(alias), label="export archive")

    assert alias.is_symlink()
    assert not target.exists()
