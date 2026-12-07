"""Lossless source envelopes for the pinned OpenPLC POU serializers.

This is the persistence boundary, not a PLC compiler or a host-code evaluator.
Graphical bodies are opaque at this layer: a graph adapter must supply the
validated native serialization, never untrusted React Flow data.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.lexical import blank_trivia
from openplc_engineering_mcp.openplc.native_bridge import invoke_native

_KEYWORDS = {"program": "PROGRAM", "function": "FUNCTION", "function-block": "FUNCTION_BLOCK"}
_EXTENSIONS = {"st": ".st", "il": ".il", "ld": ".ld", "fbd": ".fbd", "python": ".py", "cpp": ".cpp"}
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_DOC = re.compile(r"^[\s\ufeff]*\(\*(?P<text>.*?)\*\)[ \t\r\n]*", re.DOTALL)
_HEADER = re.compile(
    r"(?P<lead>[\s\ufeff]*)(?P<kind>FUNCTION_BLOCK|FUNCTION|PROGRAM)[ \t]+"
    r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)"
    r"(?:[ \t]*:[ \t]*(?P<return>[A-Za-z_][A-Za-z0-9_]*))?[ \t]*"
    r"(?:\r?\n|\Z)",
    re.IGNORECASE,
)
_VAR = re.compile(
    r"\s*(?:VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_EXTERNAL|VAR_TEMP|VAR_GLOBAL|VAR)\b",
    re.IGNORECASE,
)
_END_VAR = re.compile(r"\bEND_VAR\b", re.IGNORECASE)
_RAW_VAR = re.compile(
    r"\b(?:VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_EXTERNAL|VAR_TEMP|VAR_GLOBAL|VAR|END_VAR)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SourceEnvelope:
    """Exact source segments; their concatenation is the original source."""

    documentation: str
    header: str
    declarations: str
    body: str
    terminal: str
    return_type: str | None

    @property
    def content(self) -> str:
        return self.documentation + self.header + self.declarations + self.body + self.terminal


def validate_identity(pou_type: str, language: str, name: str, return_type: str | None) -> str:
    """Return canonical extension for a legal language/category/identity."""
    if pou_type not in _KEYWORDS or language not in _EXTENSIONS:
        raise ToolError("Unsupported POU category or language")
    if language in {"python", "cpp"} and pou_type != "function-block":
        raise ToolError(f"{language} supports Function Blocks only")
    if not _IDENTIFIER.fullmatch(name):
        raise ToolError("Invalid POU name: expected an IEC identifier")
    if pou_type == "function":
        if return_type is None or not _IDENTIFIER.fullmatch(return_type):
            raise ToolError("Function must declare a valid return type")
    elif return_type is not None:
        raise ToolError("Only Functions may declare a return type")
    return _EXTENSIONS[language]


def native_destination(pou_type: str, language: str, name: str, return_type: str | None) -> tuple[str, str]:
    """Get the upstream identity and path mapping, checked against the allowed layout."""
    expected_extension = validate_identity(pou_type, language, name, return_type)
    result = invoke_native("pou_identity", name, language=language, kind=pou_type)
    if (not isinstance(result, dict) or result.get("extension") != expected_extension
            or result.get("folder") not in {"programs", "functions", "function-blocks"}):
        raise ToolError("Invalid native POU destination")
    return result["folder"], expected_extension


def _declaration_end(region: str, *, graphical: bool = False) -> int:
    """Scan only leading, closed VAR blocks, not keywords in the body."""
    # The native graphical parser anchors its JSON at a column-zero brace.
    # Restrict the declaration scan to the same region.
    if graphical:
        brace = re.search(r"^\{", region, re.MULTILINE)
        if brace:
            region = region[:brace.start()]
    code = blank_trivia(region)
    pos = 0
    while opening := _VAR.match(code, pos):
        closing = _END_VAR.search(code, opening.end())
        if closing is None:
            raise ToolError("Declaration block is missing END_VAR")
        # A new declaration section cannot begin inside an open one. Otherwise
        # the closing keyword of the second section is mistaken for the first.
        for line in code[opening.end():closing.start()].splitlines():
            if _VAR.match(line):
                raise ToolError("Declaration block is missing END_VAR before another VAR block")
        pos = closing.end()
    return pos


def split_source(content: str, pou_type: str, name: str, language: str) -> SourceEnvelope:
    """Split a canonical native POU without normalizing any source bytes.

    Refuse ambiguous envelopes rather than guessing where an edit belongs.
    The terminal keyword must occupy its own final line, matching the native
    serializers. Compiler validity of the body is deliberately separate.
    """
    documentation = _DOC.match(content)
    doc_end = documentation.end() if documentation else 0
    header = _HEADER.match(content, doc_end)
    if header is None or header.group("kind").upper() != _KEYWORDS.get(pou_type):
        raise ToolError("POU declaration category does not match target")
    if header.group("name") != name:
        raise ToolError("POU declaration name does not match target")
    return_type = header.group("return")
    validate_identity(pou_type, language, name, return_type)
    keyword = "END_" + _KEYWORDS[pou_type]
    terminal = re.search(
        rf"^[ \t]*{keyword}[ \t]*(?:\r?\n)?[ \t\r\n]*\Z",
        content,
        re.IGNORECASE | re.MULTILINE,
    )
    if terminal is None or terminal.start() < header.end():
        raise ToolError(f"POU is missing its final {keyword}")
    region = content[header.end():terminal.start()]
    end = _declaration_end(region, graphical=language in {"ld", "fbd"})
    return SourceEnvelope(
        content[:doc_end],
        content[doc_end:header.end()],
        region[:end],
        region[end:],
        content[terminal.start():],
        return_type,
    )


def _documentation_text(documentation: str, newline: str) -> str:
    if "(*" in documentation or "*)" in documentation:
        raise ToolError("Documentation must not contain IEC comment delimiters")
    return f"(* {documentation.strip()} *){newline}{newline}" if documentation.strip() else ""


def _declarations_text(declarations: str) -> str:
    end = _declaration_end(declarations)
    if declarations[end:].strip():
        raise ToolError("Signature must contain only complete VAR declaration blocks")
    return declarations[:end]


def _validate_body(body: str, pou_type: str, language: str) -> None:
    # The pinned upstream parser searches raw END_VAR/VAR and END keywords.
    # Reject text that would be silently consumed as an interface or truncated
    # by that parser rather than publishing bytes with different semantics.
    if language not in {"ld", "fbd"} and _RAW_VAR.search(body):
        raise ToolError("Body contains a keyword ambiguous to the native declaration parser")
    if language in {"st", "il", "ld", "fbd"}:
        keyword = "END_" + _KEYWORDS[pou_type]
        if re.search(rf"\b{keyword}\b", body, re.IGNORECASE):
            raise ToolError("Body contains a keyword ambiguous to the native terminal parser")


def build_graph_body(
    pou_type: str, name: str, language: str, declarations: str, graph_spec: dict[str, Any],
) -> str:
    """Build only the explicitly supported domain graph; never accept raw native nodes."""
    if language not in {"ld", "fbd"}:
        raise ToolError("Graph specs require LD or FBD")
    variables = _declarations_text(declarations)
    try:
        spec = json.dumps(graph_spec, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ToolError("Graph spec must be JSON data") from exc
    result = invoke_native("build_graph", variables, name=name, kind=pou_type, language=language, spec=spec)
    if not isinstance(result, dict) or result.get("name") != name:
        raise ToolError("Invalid native graph result")
    body = json.dumps(result, indent=2, ensure_ascii=False)
    _validate_body(body, pou_type, language)
    return body


def serialize_source(
    pou_type: str,
    name: str,
    language: str,
    *,
    declarations: str,
    body: str | None,
    return_type: str | None = None,
    documentation: str = "",
) -> str:
    """Compose the pinned native textual, hybrid or graphical envelope.

    The body is internal serialized project data, not a public graphical API.
    """
    validate_identity(pou_type, language, name, return_type)
    variables = _declarations_text(declarations)
    _documentation_text(documentation, "\n")  # Check unsafe delimiters before native serialization.
    _validate_body(body or "", pou_type, language)
    result = invoke_native(
        "serialize_pou", variables, name=name, kind=pou_type, language=language,
        return_type=return_type or "", documentation=documentation, body=body or "",
    )
    if not isinstance(result, str):
        raise ToolError("Invalid native POU serialization")
    split_source(result, pou_type, name, language)
    return result


def edit_source(
    content: str,
    pou_type: str,
    name: str,
    language: str,
    *,
    declarations: str | None = None,
    body: str | None = None,
    documentation: str | None = None,
    return_type: str | None = None,
) -> str:
    """Replace selected envelope fields and keep all other segments verbatim.

    None means unchanged; an empty documentation or declaration string clears
    that section. A Function return type cannot be cleared.
    """
    source = split_source(content, pou_type, name, language)
    newline = "\r\n" if "\r\n" in source.header else "\n"
    doc = source.documentation
    header = source.header
    if documentation is not None:
        # Keep a pre-existing BOM, including one in the documentation prefix.
        bom = "\ufeff" if (doc or header).startswith("\ufeff") else ""
        if bom and header.startswith("\ufeff"):
            header = header[1:]
        doc = bom + _documentation_text(documentation, newline)

    if return_type is not None:
        validate_identity(pou_type, language, name, return_type)
        match = _HEADER.fullmatch(header)
        if match is None or match.group("return") is None:
            raise ToolError("Could not locate Function return type")
        start, end = match.span("return")
        header = header[:start] + return_type + header[end:]

    variables = source.declarations if declarations is None else _declarations_text(declarations)
    if declarations is not None and variables.strip():
        invoke_native("validate_declarations", variables)
    body_region = source.body
    if body is not None:
        _validate_body(body, pou_type, language)
        body_region = newline + body.strip("\r\n") + newline
    elif variables and (not body_region or not body_region[0].isspace()):
        body_region = newline + body_region

    result = doc + header + variables + body_region + source.terminal
    split_source(result, pou_type, name, language)
    return result
