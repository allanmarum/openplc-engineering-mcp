"""Language capability and graphical vocabulary discovery tests."""

from openplc_engineering_mcp.openplc.languages import get_supported_languages, require_language


def test_supported_languages_includes_required_ids() -> None:
    result = get_supported_languages()
    ids = [language["id"] for language in result["languages"]]
    assert ids == ["st", "il", "ld", "fbd", "python", "cpp", "sfc"]
    assert result["upstream"]["commit"] == "cc4b3bf874628deae0cdf71bc1ac20ec18ee342a"
    assert result["validation_target"] == "OpenPLC Runtime v4"


def test_st_is_fully_supported_except_runtime_qualification() -> None:
    st = require_language("st")
    assert st["body_kind"] == "textual"
    assert st["file_extensions"] == [".st"]
    assert st["legal_pou_kinds"] == ["program", "function", "function-block"]
    assert st["native_loading"] == "supported"
    assert st["native_saving"] == "supported"
    assert st["native_compilation"] == "supported"
    assert st["mcp_inspection"] == "supported"
    assert st["mcp_mutation"] == "supported"
    assert st["runtime_qualification"] == "NOT_YET_QUALIFIED"
    assert st["native_runtime_support"] == "not_yet_qualified"


def test_sfc_is_classified_as_stub_without_extension() -> None:
    sfc = require_language("sfc")
    assert sfc["file_extensions"] == []
    assert sfc["native_loading"] == "unsupported"
    assert sfc["native_saving"] == "unsupported"
    assert sfc["native_compilation"] == "unsupported"
    assert sfc["mcp_inspection"] == "unsupported"
    assert sfc["cli_create"] == "unsupported"
    assert any(
        "extension" in reason.lower() or "serializer" in reason.lower()
        for reason in sfc["unsupported_reasons"]
    )


def test_python_and_cpp_are_function_block_only() -> None:
    for language_id in ("python", "cpp"):
        language = require_language(language_id)
        assert language["legal_pou_kinds"] == ["function-block"]
        assert language["body_kind"] == "hybrid"
        assert language["mcp_mutation"] == "partial"
        assert language["cli_create"] == "unsupported"


def test_graphical_vocabulary_for_ld_and_fbd() -> None:
    result = get_supported_languages()
    ld_nodes = {node["kind"] for node in result["graphical_vocabulary"]["ld"]["nodes"]}
    assert {"powerRail", "contact", "coil", "block", "variable", "parallel"} <= ld_nodes

    fbd_nodes = {node["kind"] for node in result["graphical_vocabulary"]["fbd"]["nodes"]}
    assert {
        "block",
        "input-variable",
        "output-variable",
        "inout-variable",
        "connector",
        "continuation",
        "comment",
    } <= fbd_nodes

    ld_contact = next(
        node
        for node in result["graphical_vocabulary"]["ld"]["nodes"]
        if node["kind"] == "contact"
    )
    assert {port["id"] for port in ld_contact["ports"]} == {"input", "output"}
    assert "negated" in ld_contact["variants"]

    fbd_input = next(
        node
        for node in result["graphical_vocabulary"]["fbd"]["nodes"]
        if node["kind"] == "input-variable"
    )
    assert {port["id"] for port in fbd_input["ports"]} == {"output-variable"}


def test_require_language_rejects_unknown() -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="Unknown language"):
        require_language("cobol")


def test_public_language_matrix_uses_native_vocabulary() -> None:
    from openplc_engineering_mcp.openplc.native_bridge import invoke_native

    native = invoke_native("language_vocabulary", "")
    public = get_supported_languages()
    for entry in public["languages"]:
        native_entry = native["languages"][entry["id"]]
        assert entry["file_extensions"] == native_entry["extensions"]
        assert entry["legal_pou_kinds"] == native_entry["kinds"]
    for language, vocabulary in public["graphical_vocabulary"].items():
        assert {node["kind"] for node in vocabulary["nodes"]} == set(native["graphical"][language])
