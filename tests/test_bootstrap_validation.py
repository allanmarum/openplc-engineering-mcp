"""Regression coverage for bootstrap-validation native-test result verification."""

from __future__ import annotations

import importlib.util
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap-validation.py"


def _load_bootstrap() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bootstrap_validation", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bootstrap = _load_bootstrap()


def _write_junit(
    path: Path,
    cases: list[tuple[str, str | None]],
    suite_attrs: dict[str, str] | None = None,
) -> None:
    """Write a minimal pytest-style JUnit report.

    Each case is ``(name, child_tag_or_None)`` where ``child_tag`` is one of
    ``failure``, ``error``, ``skipped``, or ``None`` for a pass.
    """
    attrs = {"name": "pytest", "errors": "0", "failures": "0", "skipped": "0", "tests": str(len(cases))}
    if suite_attrs:
        attrs.update(suite_attrs)
    suite = ET.Element("testsuite", attrs)
    for name, child in cases:
        case = ET.SubElement(suite, "testcase", {"classname": "tests.test_lifecycle_native", "name": name})
        if child is not None:
            ET.SubElement(case, child, {"message": child})
    ET.ElementTree(suite).write(path, encoding="utf-8", xml_declaration=True)


def test_discover_native_test_names_returns_all_module_tests() -> None:
    names = bootstrap.discover_native_test_names(bootstrap.NATIVE_LIFECYCLE_TEST)
    assert names
    assert all(name.startswith("test_") for name in names)
    assert "test_native_lifecycle_round_trip_compiles" in names
    assert "test_native_cli_version_reports_success" in names
    assert "test_native_create_and_compile_default_project" in names
    assert "test_native_create_library" in names
    # Count is discovered, not hardcoded; adding a test must not break bootstrap.
    assert len(names) >= 4


def test_discover_native_test_names_rejects_empty_module(tmp_path: Path) -> None:
    empty = tmp_path / "empty_tests.py"
    empty.write_text("def helper() -> None:\n    pass\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="No native lifecycle tests"):
        bootstrap.discover_native_test_names(empty)


def test_verify_native_lifecycle_junit_accepts_all_passed(tmp_path: Path) -> None:
    expected = ["test_alpha", "test_beta"]
    report = tmp_path / "ok.xml"
    _write_junit(report, [(name, None) for name in expected])
    bootstrap.verify_native_lifecycle_junit(report, expected)


def test_verify_native_lifecycle_junit_rejects_missing_test(tmp_path: Path) -> None:
    report = tmp_path / "missing.xml"
    _write_junit(report, [("test_alpha", None)])
    with pytest.raises(RuntimeError, match="missing expected test: test_beta"):
        bootstrap.verify_native_lifecycle_junit(report, ["test_alpha", "test_beta"])


def test_verify_native_lifecycle_junit_rejects_skipped_test(tmp_path: Path) -> None:
    report = tmp_path / "skipped.xml"
    _write_junit(report, [("test_alpha", None), ("test_beta", "skipped")])
    with pytest.raises(RuntimeError, match="skipped: test_beta"):
        bootstrap.verify_native_lifecycle_junit(report, ["test_alpha", "test_beta"])


def test_verify_native_lifecycle_junit_rejects_failed_test(tmp_path: Path) -> None:
    report = tmp_path / "failed.xml"
    _write_junit(report, [("test_alpha", "failure"), ("test_beta", None)])
    with pytest.raises(RuntimeError, match="failed: test_alpha"):
        bootstrap.verify_native_lifecycle_junit(report, ["test_alpha", "test_beta"])


def test_verify_native_lifecycle_junit_rejects_error_test(tmp_path: Path) -> None:
    report = tmp_path / "error.xml"
    _write_junit(report, [("test_alpha", "error")])
    with pytest.raises(RuntimeError, match="error: test_alpha"):
        bootstrap.verify_native_lifecycle_junit(report, ["test_alpha"])


def test_verify_native_lifecycle_junit_rejects_missing_report(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="JUnit report missing"):
        bootstrap.verify_native_lifecycle_junit(tmp_path / "absent.xml", ["test_alpha"])


def test_verify_native_lifecycle_junit_rejects_malformed_xml(tmp_path: Path) -> None:
    report = tmp_path / "bad.xml"
    report.write_text("<testsuite>", encoding="utf-8")
    with pytest.raises(RuntimeError, match="not valid XML"):
        bootstrap.verify_native_lifecycle_junit(report, ["test_alpha"])


def test_verify_native_lifecycle_junit_rejects_empty_expected_list(tmp_path: Path) -> None:
    report = tmp_path / "empty-expected.xml"
    _write_junit(report, [("test_alpha", None)])
    with pytest.raises(RuntimeError, match="must not be empty"):
        bootstrap.verify_native_lifecycle_junit(report, [])


def test_verify_native_lifecycle_junit_works_with_real_native_collection(tmp_path: Path) -> None:
    """A synthetic report matching discovered names must pass without hardcoding counts."""
    expected = bootstrap.discover_native_test_names(bootstrap.NATIVE_LIFECYCLE_TEST)
    report = tmp_path / "real-names.xml"
    _write_junit(report, [(name, None) for name in expected])
    bootstrap.verify_native_lifecycle_junit(report, expected)
