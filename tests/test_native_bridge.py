"""D4 integration checks: real upstream parsers, never substituted engineering rules."""

import json
from pathlib import Path

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc import native_bridge
from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_source import serialize_source

ROOT = Path(__file__).resolve().parents[1]
LANGUAGE_KINDS = [
    (language, kind)
    for language in ("st", "il", "ld", "fbd")
    for kind in ("program", "function-block", "function")
] + [("python", "function-block"), ("cpp", "function-block")]


def test_native_bridge_pins_match_validation_manifest() -> None:
    pins = json.loads((ROOT / "environment/validation.json").read_text())
    assert pins["openplc"]["commit"] == native_bridge._PIN
    assert pins["openplc"]["package_lock_sha256"] == native_bridge._LOCK_SHA
    assert "v" + pins["node"]["version"] == native_bridge._NODE_VERSION
    assert pins["strucpp"]["version"] == native_bridge._STRUCPP_VERSION


def test_native_bridge_fails_closed_without_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENPLC_MCP_NATIVE_ROOT", raising=False)
    with pytest.raises(ToolError, match="OPENPLC_MCP_NATIVE_ROOT"):
        invoke_native("parse_variables", "VAR a : INT; END_VAR")


def test_native_bridge_fails_closed_on_wrong_installation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPENPLC_MCP_NATIVE_ROOT", str(tmp_path))
    with pytest.raises(ToolError, match="installation|pinned Node"):
        invoke_native("parse_variables", "VAR a : INT; END_VAR")


def test_native_bridge_rejects_unexpected_parameters() -> None:
    with pytest.raises(ToolError, match="operation parameters"):
        invoke_native("parse_variables", "VAR a : INT; END_VAR", protocol="2")


def test_native_pou_header_projection() -> None:
    result = invoke_native(
        "inspect_pou_header", "\ufeffFUNCTION Add : INT\r\n",
        kind="function", documentation="(* Add one *)",
    )
    assert result == {"name": "Add", "return_type": "INT", "documentation": "Add one"}
    with pytest.raises(ToolError, match="Invalid native POU header"):
        invoke_native("inspect_pou_header", "FUNCTION Add : INT junk", kind="function", documentation="")


def test_native_variable_multi_declaration() -> None:
    result = invoke_native("parse_variables", "VAR\n    a, b : INT;\nEND_VAR")
    assert [v["name"] for v in result] == ["a", "b"]
    assert [v["type"] for v in result] == ["INT", "INT"]


def test_native_variable_multiline_and_line_comment() -> None:
    result = invoke_native("parse_variables", "VAR\n    a,\n    b : INT; // shared\nEND_VAR")
    assert [v["name"] for v in result] == ["a", "b"]
    assert [v["documentation"] for v in result] == ["shared", "shared"]


def test_native_syntax_error_is_not_a_partial_result() -> None:
    with pytest.raises(ToolError, match="line"):
        invoke_native("parse_variables", "VAR\n    a : INT;\n    invalid syntax;\nEND_VAR")


@pytest.mark.parametrize(("language", "kind"), LANGUAGE_KINDS)
def test_native_pou_canonical_roundtrip(language: str, kind: str) -> None:
    name = "Probe"
    bodies = {
        "st": "a := b;",
        "il": "LD b\nST a",
        "python": "def block_loop():\n    return None",
        "cpp": "void loop() {}",
        "ld": json.dumps({"name": name, "rungs": []}, indent=2),
        "fbd": json.dumps({"name": name, "rung": {"comment": "", "edges": [], "nodes": []}}, indent=2),
    }
    source = serialize_source(
        kind, name, language, declarations="VAR\n    a, b : INT;\nEND_VAR",
        body=bodies[language], return_type="INT" if kind == "function" else None,
        documentation="Native roundtrip",
    )
    result = invoke_native("roundtrip_pou", source, language=language, kind=kind)
    assert result["model"] == result["reparsed"]
    assert result["serialized"] == source
    assert result["model"]["name"] == name
    assert result["model"]["body"]["language"] == language
    assert [v["name"] for v in result["model"]["interface"]["variables"]] == ["a", "b"]


@pytest.mark.parametrize("source", [
    "TYPE\n  Probe : (Idle, Run) := Idle;\nEND_TYPE",
    "TYPE\n  Probe : STRUCT\n    a, b : INT;\n  END_STRUCT;\nEND_TYPE",
    "TYPE\n  Probe : ARRAY [0..9, 1..2] OF INT;\nEND_TYPE",
])
def test_native_datatype_roundtrip(source: str) -> None:
    before = invoke_native("parse_datatype", source, name="Probe")
    serialized = invoke_native("roundtrip_datatype", source, name="Probe")
    assert invoke_native("parse_datatype", serialized, name="Probe") == before


def test_bridge_only_imports_upstream_and_no_local_grammar() -> None:
    # Architectural tripwire, not a proof of semantic equivalence.
    adapter = (ROOT / "src/openplc_engineering_mcp/openplc/native_bridge.cjs").read_text()
    for function in (
        "parseVariableDeclarations", "parseDataTypeFromText", "serializeDataTypeToText",
        "parseTextualPouFromString", "parseHybridPouFromString", "parseGraphicalPouFromString",
        "serializePouToText",
    ):
        assert function in adapter
    for module in ("variables.py", "datatypes.py"):
        text = (ROOT / "src/openplc_engineering_mcp/openplc" / module).read_text()
        assert "\nimport re\n" not in text
        assert "invoke_native(" in text


@pytest.fixture(scope="module")
def native_graphical_probe() -> dict:
    import subprocess

    root, node = native_bridge._configuration()
    result = subprocess.run(
        [node, str(ROOT / "tests/native_graphical_probe.cjs"), str(root)],
        cwd=root, env=native_bridge._environment(), capture_output=True,
        encoding="utf-8", timeout=30, check=True,
    )
    return json.loads(result.stdout)


def test_native_graphical_factories(native_graphical_probe: dict) -> None:
    rung = native_graphical_probe["graph"]["rungs"][0]
    assert len(rung["nodes"]) == 4
    assert len(rung["edges"]) == 3
    assert {node["type"] for node in rung["nodes"]} >= {"contact", "coil"}
    assert [handle["type"] for handle in native_graphical_probe["input"]] == ["source"]
    assert [handle["type"] for handle in native_graphical_probe["output"]] == ["target"]
    assert len(native_graphical_probe["fbdGraph"]["rung"]["nodes"]) == 2
    assert len(native_graphical_probe["fbdGraph"]["rung"]["edges"]) == 1


def test_native_ladder_factory_compiles(
    native_graphical_probe: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from openplc_engineering_mcp.openplc.compiler import compile_project
    from openplc_engineering_mcp.openplc.lifecycle import create_project

    if not shutil.which("openplc-cli"):
        pytest.skip("native compiler required")
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    project = Path(create_project("NativeLadderProbe", str(tmp_path), language="ld")["path"])
    configuration_path = project / "devices/configuration.json"
    configuration = json.loads(configuration_path.read_text())
    configuration["deviceBoard"] = "OpenPLC Runtime v4"
    configuration_path.write_text(json.dumps(configuration))
    (project / "pous/programs/main.ld").write_text(native_graphical_probe["source"])
    result = compile_project(str(project))
    assert result["success"], result


def test_native_parser_cache_is_bounded_and_isolates_results(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import patch

    root, node = native_bridge._configuration()
    monkeypatch.setattr(native_bridge, "_CACHE_ENTRIES", 2)
    monkeypatch.setattr(native_bridge, "_CACHE", native_bridge.OrderedDict())
    with (
        patch.object(native_bridge, "_configuration", return_value=(root, node)) as verify,
        patch.object(native_bridge.subprocess, "run", wraps=native_bridge.subprocess.run) as run,
    ):
        source = "VAR\n    cachedVariable : INT;\nEND_VAR"
        first = invoke_native("parse_variables", source)
        first[0]["name"] = "modified"
        assert invoke_native("parse_variables", source)[0]["name"] == "cachedVariable"
        assert run.call_count == 1
        assert verify.call_count == 2
        invoke_native("parse_variables", source.replace("cachedVariable", "secondVariable"))
        invoke_native("parse_variables", source.replace("cachedVariable", "thirdVariable"))
        assert len(native_bridge._CACHE) == 2
        assert invoke_native("parse_variables", source)[0]["name"] == "cachedVariable"
        assert run.call_count == 4

def test_native_optional_library_signature(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    from openplc_engineering_mcp.openplc.native_catalog import installed_library_details

    root, _ = native_bridge._configuration()
    shutil.copyfile(root / "node_modules/strucpp/libs/oscat-basic.stlib", tmp_path / "oscat.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(tmp_path))
    result = installed_library_details("oscat-basic", "335.0.0")
    assert result["signatures"] == "available", result
    assert result["installed_version"] == "335.0.0"
    assert result["pous"]
    unavailable = "missing_or_ambiguous_installed_archive"
    missing = installed_library_details("oscat-basic", "missing")
    assert missing["signatures"] == unavailable
    assert missing["reason"] == "missing exact installed archive"
    assert installed_library_details("oscat-basic", None)["signatures"] == "available"
    shutil.copyfile(tmp_path / "oscat.stlib", tmp_path / "duplicate.stlib")
    ambiguous = installed_library_details("oscat-basic", "335.0.0")
    assert ambiguous["signatures"] == unavailable
    assert ambiguous["reason"] == "ambiguous installed archives"


def test_native_fbd_factory_compiles(
    native_graphical_probe: dict, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from openplc_engineering_mcp.openplc.compiler import compile_project
    from openplc_engineering_mcp.openplc.lifecycle import create_project

    if not shutil.which("openplc-cli"):
        pytest.skip("native compiler required")
    monkeypatch.setenv("OPENPLC_MCP_WORKSPACE_ROOTS", str(tmp_path))
    project = Path(create_project("NativeFbdProbe", str(tmp_path), language="fbd")["path"])
    configuration_path = project / "devices/configuration.json"
    configuration = json.loads(configuration_path.read_text())
    configuration["deviceBoard"] = "OpenPLC Runtime v4"
    configuration_path.write_text(json.dumps(configuration))
    (project / "pous/programs/main.fbd").write_text(native_graphical_probe["fbdSource"])
    result = compile_project(str(project))
    assert result["success"], result

    import subprocess

    root, node = native_bridge._configuration()
    snapshot = {
        "projectJson": (project / "project.json").read_text(),
        "deviceConfig": configuration_path.read_text(),
        "pinMapping": (project / "devices/pin-mapping.json").read_text(),
        "pouFiles": [{
            "relativePath": "pous/programs/main.fbd",
            "content": native_graphical_probe["fbdSource"],
        }],
        "serverFiles": [], "remoteDeviceFiles": [], "dataTypeFiles": [],
        "hmiFiles": [], "libraryManifest": "",
    }
    loaded = subprocess.run(
        [node, str(ROOT / "tests/native_project_probe.cjs"), str(root)],
        cwd=root, env=native_bridge._environment(), input=json.dumps(snapshot),
        capture_output=True, encoding="utf-8", timeout=30, check=True,
    )
    model = json.loads(loaded.stdout)
    assert model["name"] == "NativeFbdProbe"
    assert model["pous"] == [{"name": "main", "language": "fbd"}]
    expected = json.loads((project / "project.json").read_text())["data"]["configuration"]["resource"]
    assert model["tasks"] == expected["tasks"]
    assert model["instances"] == expected["instances"]


def test_native_library_manifest_and_shared_reference_projection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import copy_native_library

    from openplc_engineering_mcp.openplc.native_catalog import (
        inspect_library_references,
        installed_libraries_details,
    )
    from openplc_engineering_mcp.openplc.pou_namespace import library_pool

    path = tmp_path / "standard.stlib"
    copy_native_library(path)
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(tmp_path))
    pool = library_pool()
    archive = pool.archives[str(path)]
    assert "ton" in pool.symbols
    assert ("TON", "function-block") in archive.pous
    refs = inspect_library_references({"data": {"libraries": [
        {"name": archive.name, "version": archive.version}, {"name": "missing"},
    ]}})
    assert refs[1]["version"] is None
    results = installed_libraries_details(refs)
    assert results[0]["signatures"] == "available"
    assert results[1]["reason"] == "missing exact installed archive"
    assert library_pool() == pool


def test_native_library_pool_membership_change_is_not_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import copy_native_library

    from openplc_engineering_mcp.openplc import native_catalog
    from openplc_engineering_mcp.openplc.pou_namespace import library_pool

    copy_native_library(tmp_path / "standard.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(tmp_path))
    archive = next(iter(library_pool().archives.values()))
    resolve = native_catalog._resolve

    def changing_pool(*args, **kwargs):
        result = resolve(*args, **kwargs)
        copy_native_library(tmp_path / "duplicate.stlib")
        return result

    monkeypatch.setattr(native_catalog, "_resolve", changing_pool)
    result = native_catalog.installed_library_details(archive.name, archive.version)
    assert result["signatures"] == "unavailable"
    assert "changed during inspection" in str(result["reason"])


def test_native_library_registry_must_match_archive_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import copy_native_library

    from openplc_engineering_mcp.openplc.pou_namespace import library_pool

    path = tmp_path / "standard.stlib"
    copy_native_library(path)
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(tmp_path))
    archive = library_pool().archives[str(path)]
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"libraries": {
        archive.name: {"version": archive.version, "stlibPath": str(path)},
    }}))
    assert library_pool().archives[str(path)] == archive
    registry.write_text(json.dumps({"libraries": {
        archive.name: {"version": "wrong", "stlibPath": str(path)},
    }}))
    with pytest.raises(ToolError, match="registry identity mismatch"):
        library_pool()


def test_native_opt_in_selection_and_ambiguous_version_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import copy_native_library

    from openplc_engineering_mcp.openplc.native_catalog import installed_library_details
    from openplc_engineering_mcp.openplc.pou_namespace import library_pool, select_declared_archives

    standard = tmp_path / "standard.stlib"
    optional = tmp_path / "optional.stlib"
    copy_native_library(standard)
    copy_native_library(optional, "oscat-basic.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(tmp_path))
    pool = library_pool()
    first = pool.archives[str(standard)]
    second = pool.archives[str(optional)]
    selected = select_declared_archives(pool, [second.name, "missing", first.name, second.name])
    assert list(selected) == [second.name, first.name]
    assert selected[second.name] == second
    assert select_declared_archives(pool, []) == {}

    alternate = json.loads(optional.read_text(encoding="utf-8"))
    alternate["manifest"]["version"] = "999.0.0"
    (tmp_path / "alternate.stlib").write_text(json.dumps(alternate), encoding="utf-8")
    pool = library_pool()
    assert select_declared_archives(pool, [second.name, first.name]) == {first.name: first}
    detail = installed_library_details(second.name, second.version)
    assert detail["signatures"] == "available"
    assert detail["reason"] == "exact archive metadata only; active library name is ambiguous"
    unspecified = installed_library_details(second.name, None)
    assert unspecified["signatures"] == "missing_or_ambiguous_installed_archive"


def test_native_selection_rejects_an_incomplete_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import copy_native_library

    from openplc_engineering_mcp.openplc import pou_namespace

    copy_native_library(tmp_path / "standard.stlib")
    monkeypatch.setenv("OPENPLC_MCP_LIBRARY_ROOTS", str(tmp_path))
    pool = pou_namespace.library_pool()
    name = next(iter(pool.archives.values())).name
    monkeypatch.setattr(
        pou_namespace, "invoke_native", lambda *args, **kwargs: {"archives": [], "missing": []},
    )
    with pytest.raises(ToolError, match="Incomplete native library selection result"):
        pou_namespace.select_declared_archives(pool, [name])


def test_library_catalog_refuses_ambiguous_function_block_declarations(tmp_path: Path) -> None:
    from conftest import copy_native_library

    path = tmp_path / "standard.stlib"
    copy_native_library(path)
    archive = json.loads(path.read_text(encoding="utf-8"))
    block = dict(archive["manifest"]["functionBlocks"][0])
    block["name"] = block["name"].lower()
    archive["manifest"]["functionBlocks"].append(block)
    with pytest.raises(ToolError):
        invoke_native("library_catalog", json.dumps(archive))
