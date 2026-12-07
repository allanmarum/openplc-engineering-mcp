"""Unit tests for native POU envelope construction and lossless field edits."""

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.pou_source import edit_source, serialize_source, split_source


@pytest.mark.parametrize(
    ("pou_type", "language", "body", "return_type"),
    [
        ("program", "st", "x := TRUE;", None),
        ("function", "il", "LD x\nST Demo", "BOOL"),
        ("function-block", "python", "def block_loop():\n    return None", None),
        ("function-block", "cpp", "void loop() {\n}", None),
        ("program", "ld", '{"name":"Demo","rungs":[]}', None),
        ("program", "fbd", '{"name":"Demo","rung":{"nodes":[],"edges":[]}}', None),
    ],
)
def test_native_envelope_parts(
    pou_type: str, language: str, body: str, return_type: str | None
) -> None:
    content = serialize_source(
        pou_type, "Demo", language,
        declarations="VAR_INPUT\n    x : BOOL;\nEND_VAR",
        body=body, return_type=return_type, documentation="Demo documentation",
    )
    parsed = split_source(content, pou_type, "Demo", language)
    assert parsed.content == content
    if language in {"ld", "fbd"}:
        assert json.loads(parsed.body) == json.loads(body)
    else:
        assert parsed.body.strip("\r\n") == body
    assert parsed.return_type == return_type
    assert "x : BOOL" in parsed.declarations


def test_documentation_edit_does_not_reformat_interface_or_body() -> None:
    original = (
        "\ufeff(* old *)\r\n\r\nPROGRAM Demo\r\n"
        "  VAR\r\n    x   : BOOL;\r\n  END_VAR\r\n\r\n"
        "   x := TRUE;  \r\nEND_PROGRAM\r\n"
    )
    edited = edit_source(original, "program", "Demo", "st", documentation="new")
    assert edited == original.replace("old", "new", 1)


def test_interface_edit_preserves_graphical_body_bytes() -> None:
    original = (
        "PROGRAM Demo\nVAR\n x : BOOL;\nEND_VAR\n\n"
        '{"name":"Demo","rungs":[],"native-extension":{"data":"preserve"}}\n'
        "END_PROGRAM\n"
    )
    edited = edit_source(original, "program", "Demo", "ld", declarations="VAR\n y : BOOL;\nEND_VAR")
    assert edited == original.replace("x : BOOL", "y : BOOL", 1)


def test_function_return_type_edit_is_localized() -> None:
    original = "FUNCTION Demo : INT\nVAR\nEND_VAR\nDemo := 1;\nEND_FUNCTION\n"
    assert edit_source(original, "function", "Demo", "st", return_type="DINT") == (
        original.replace(": INT", ": DINT", 1)
    )


def test_whole_body_edit_keeps_other_segments() -> None:
    original = "(* doc *)\nPROGRAM Demo\nVAR\n x : INT;\nEND_VAR\nx := 1;\nEND_PROGRAM\n"
    edited = edit_source(original, "program", "Demo", "st", body="x := 2;")
    assert edited == original.replace("x := 1;", "x := 2;")


def test_reject_incomplete_signature() -> None:
    with pytest.raises(ToolError, match="missing END_VAR"):
        serialize_source("program", "Demo", "st", declarations="VAR\n x : INT;", body="")


def test_reject_signature_containing_body() -> None:
    with pytest.raises(ToolError, match="only complete VAR"):
        serialize_source(
            "program", "Demo", "st", declarations="VAR\nEND_VAR\nx := 1;", body=""
        )


@pytest.mark.parametrize(
    ("pou_type", "language", "name", "return_type"),
    [
        ("program", "cpp", "Demo", None),
        ("function", "python", "Demo", "INT"),
        ("function", "st", "Demo", None),
        ("program", "sfc", "Demo", None),
        ("program", "st", "../Demo", None),
    ],
)
def test_invalid_identity_is_rejected(
    pou_type: str, language: str, name: str, return_type: str | None
) -> None:
    with pytest.raises(ToolError):
        serialize_source(pou_type, name, language, declarations="", body="", return_type=return_type)


def test_native_parser_ambiguous_keywords_are_rejected() -> None:
    with pytest.raises(ToolError, match="ambiguous"):
        serialize_source("program", "Demo", "st", declarations="", body="(* END_PROGRAM *)")
    with pytest.raises(ToolError, match="ambiguous"):
        serialize_source(
            "function-block", "Demo", "python", declarations="", body='print("END_VAR")'
        )


def test_missing_terminal_is_rejected() -> None:
    with pytest.raises(ToolError, match="final END_PROGRAM"):
        split_source("PROGRAM Demo\nx := 1;", "program", "Demo", "st")


def test_reject_nested_declaration_block() -> None:
    with pytest.raises(ToolError, match="missing END_VAR"):
        serialize_source(
            "program", "Demo", "st",
            declarations="VAR\n x : INT;\nVAR_INPUT\n y : INT;\nEND_VAR",
            body="",
        )
