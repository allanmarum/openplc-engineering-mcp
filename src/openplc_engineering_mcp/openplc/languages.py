"""Language and engineering capability discovery for the pinned OpenPLC Editor."""

from typing import Any, Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native

# Pinned OpenPLC Editor v4.4.0 / commit cc4b3bf874628deae0cdf71bc1ac20ec18ee342a.
_UPSTREAM_COMMIT = "cc4b3bf874628deae0cdf71bc1ac20ec18ee342a"
_UPSTREAM_VERSION = "4.4.0"
_VALIDATION_TARGET = "OpenPLC Runtime v4"

BodyKind = Literal["textual", "hybrid", "graphical"]
CapabilityState = Literal[
    "supported",
    "partial",
    "unsupported",
    "stub",
    "not_yet_qualified",
]


class LanguageCapability(TypedDict):
    """One language's native and MCP capability facts."""

    id: str
    display_name: str
    body_kind: BodyKind
    file_extensions: list[str]
    legal_pou_kinds: list[str]
    native_recognition: CapabilityState
    native_loading: CapabilityState
    native_saving: CapabilityState
    native_editing: CapabilityState
    native_compilation: CapabilityState
    native_runtime_support: CapabilityState
    mcp_inspection: CapabilityState
    mcp_mutation: CapabilityState
    cli_create: CapabilityState
    targets: list[str]
    compilation_notes: str
    runtime_qualification: str
    unsupported_reasons: list[str]
    evidence: list[str]


class GraphicalPortVocabulary(TypedDict):
    """Stable port identifiers used by native LD/FBD node handles."""

    id: str
    direction: Literal["input", "output", "bidirectional"]
    description: str


class GraphicalNodeVocabulary(TypedDict):
    """One native graphical node kind and its connection surface."""

    kind: str
    description: str
    variants: list[str]
    ports: list[GraphicalPortVocabulary]
    required_metadata: list[str]


class GraphicalVocabulary(TypedDict):
    """Read-side engineering vocabulary for one graphical language."""

    language: str
    body_shape: str
    nodes: list[GraphicalNodeVocabulary]
    connection_rules: list[str]
    evidence: list[str]


class SupportedLanguagesResult(TypedDict):
    """Full language/capability discovery result."""

    upstream: dict[str, str]
    validation_target: str
    languages: list[LanguageCapability]
    graphical_vocabulary: dict[str, GraphicalVocabulary]
    notes: list[str]


class NativeLanguage(TypedDict):
    extensions: list[str]
    kinds: list[str]


def _native_vocabulary() -> dict[str, Any]:
    result = invoke_native("language_vocabulary", "")
    if not isinstance(result, dict):
        raise ToolError("Invalid native language vocabulary")
    languages = result.get("languages")
    if not isinstance(languages, dict) or set(languages) != {"st", "il", "ld", "fbd", "python", "cpp", "sfc"}:
        raise ToolError("Unexpected native language identifiers")
    for key, entry in languages.items():
        if not isinstance(entry, dict) or not all(
            isinstance(entry.get(field), list) and all(isinstance(value, str) for value in entry[field])
            for field in ("extensions", "kinds")
        ):
            raise ToolError(f"Invalid native language vocabulary: {key}")
        if (key == "sfc") != (not entry["extensions"]) or not entry["kinds"]:
            raise ToolError(f"Unexpected native language persistence: {key}")
    graphical = result.get("graphical")
    if not isinstance(graphical, dict) or not all(
        isinstance(graphical.get(key), list) and all(isinstance(item, str) for item in graphical[key])
        for key in ("ld", "fbd")
    ):
        raise ToolError("Invalid native graphical node vocabulary")
    return result


def _qualified_graphical_vocabulary(native: dict[str, Any]) -> dict[str, GraphicalVocabulary]:
    # The descriptive metadata and mutation qualification are MCP policy;
    # node kinds and placement variants must agree with the native sources.
    vocabulary = {"ld": _ld_vocabulary(), "fbd": _fbd_vocabulary()}
    for language, value in vocabulary.items():
        known = {node["kind"]: node for node in value["nodes"]}
        if set(known) != set(native["graphical"][language]):
            raise ToolError(f"Native {language} node vocabulary differs from the qualified MCP projection")
    placement = native.get("ldPlacement")
    if not isinstance(placement, list):
        raise ToolError("Invalid native LD placement vocabulary")
    ld = {node["kind"]: node for node in vocabulary["ld"]["nodes"]}
    for item in placement:
        if not isinstance(item, dict) or item.get("kind") not in ld:
            raise ToolError("Unexpected native LD placement kind")
        if item["kind"] in {"contact", "coil"} and item.get("variant") not in ld[item["kind"]]["variants"]:
            raise ToolError("Unexpected native LD placement variant")
    return vocabulary


_TEXTUAL_EVIDENCE = [
    "src/frontend/utils/PLC/pou-file-extensions.ts",
    "src/frontend/utils/PLC/pou-text-serializer.ts",
    "src/frontend/utils/PLC/pou-text-parser.ts",
    "src/frontend/utils/plc-constants/types.ts",
]
_HYBRID_EVIDENCE = [
    "src/frontend/utils/PLC/pou-file-extensions.ts",
    "src/frontend/utils/PLC/pou-text-serializer.ts",
    "src/frontend/utils/PLC/pou-text-parser.ts",
    "src/backend/shared/utils/PLC/preprocess-pous.ts",
    "src/frontend/utils/plc-constants/types.ts",
]
_GRAPHICAL_EVIDENCE = [
    "src/frontend/utils/PLC/pou-file-extensions.ts",
    "src/frontend/utils/PLC/pou-text-serializer.ts",
    "src/frontend/utils/PLC/pou-text-parser.ts",
    "src/backend/shared/transpilers/st-transpiler/walker/ld.ts",
    "src/backend/shared/transpilers/st-transpiler/walker/fbd.ts",
    "src/frontend/utils/graphical/placement-elements.ts",
]
_SFC_EVIDENCE = [
    "src/frontend/utils/PLC/pou-file-extensions.ts",
    "src/frontend/utils/PLC/pou-text-serializer.ts",
    "src/frontend/components/_features/[workspace]/editor/graphical/SFC/index.tsx",
    "src/frontend/utils/graphical/placement-elements.ts",
    "src/middleware/shared/ports/xml-types/old-editor/pous/pou-xml.ts",
    "src/backend/shared/transpilers/transpile-from-port.ts",
]


def _language(
    *,
    language_id: str,
    display_name: str,
    body_kind: BodyKind,
    extensions: list[str],
    kinds: list[str],
    recognition: CapabilityState,
    loading: CapabilityState,
    saving: CapabilityState,
    editing: CapabilityState,
    compilation: CapabilityState,
    mcp_inspection: CapabilityState,
    mcp_mutation: CapabilityState,
    cli_create: CapabilityState,
    compilation_notes: str,
    unsupported_reasons: list[str],
    evidence: list[str],
) -> LanguageCapability:
    return {
        "id": language_id,
        "display_name": display_name,
        "body_kind": body_kind,
        "file_extensions": extensions,
        "legal_pou_kinds": kinds,
        "native_recognition": recognition,
        "native_loading": loading,
        "native_saving": saving,
        "native_editing": editing,
        "native_compilation": compilation,
        "native_runtime_support": "not_yet_qualified",
        "mcp_inspection": mcp_inspection,
        "mcp_mutation": mcp_mutation,
        "cli_create": cli_create,
        "targets": [_VALIDATION_TARGET],
        "compilation_notes": compilation_notes,
        "runtime_qualification": "NOT_YET_QUALIFIED",
        "unsupported_reasons": unsupported_reasons,
        "evidence": evidence,
    }


def _ld_vocabulary() -> GraphicalVocabulary:
    return {
        "language": "ld",
        "body_shape": '{"name": string, "rungs": [{"id": string, "nodes": Node[], "edges": Edge[]}]}',
        "nodes": [
            {
                "kind": "powerRail",
                "description": "Left or right power rail endpoint for a rung.",
                "variants": ["left", "right"],
                "ports": [
                    {
                        "id": "left-rail",
                        "direction": "output",
                        "description": "Left rail power source handle.",
                    },
                    {
                        "id": "right-rail",
                        "direction": "input",
                        "description": "Right rail power sink handle.",
                    },
                ],
                "required_metadata": ["id", "type", "data.variant", "position"],
            },
            {
                "kind": "contact",
                "description": "Normally-open, negated, or edge contact reading a boolean.",
                "variants": ["default", "negated", "risingEdge", "fallingEdge"],
                "ports": [
                    {"id": "input", "direction": "input", "description": "Power flow in."},
                    {"id": "output", "direction": "output", "description": "Power flow out."},
                ],
                "required_metadata": ["id", "type", "data.variable.name", "data.variant"],
            },
            {
                "kind": "coil",
                "description": "Coil writing a boolean, including set/reset storage variants.",
                "variants": ["default", "negated", "risingEdge", "fallingEdge", "set", "reset"],
                "ports": [
                    {"id": "input", "direction": "input", "description": "Power flow in."},
                    {"id": "output", "direction": "output", "description": "Power flow out."},
                ],
                "required_metadata": ["id", "type", "data.variable.name", "data.variant"],
            },
            {
                "kind": "block",
                "description": "Function or function-block instance placed on a rung.",
                "variants": ["function", "function-block", "function-block-instance"],
                "ports": [
                    {"id": "EN", "direction": "input", "description": "Optional execution enable pin."},
                    {"id": "ENO", "direction": "output", "description": "Optional execution done pin."},
                ],
                "required_metadata": [
                    "id",
                    "type",
                    "data.variant.name",
                    "data.variable.name",
                    "data.numericId",
                ],
            },
            {
                "kind": "variable",
                "description": "LD pin-variable box bound to a block formal parameter.",
                "variants": ["input", "output"],
                "ports": [
                    {"id": "input", "direction": "input", "description": "Power flow in."},
                    {"id": "output", "direction": "output", "description": "Power flow out."},
                ],
                "required_metadata": [
                    "id",
                    "type",
                    "data.variable.name",
                    "data.variant",
                    "data.block.handleId",
                ],
            },
            {
                "kind": "parallel",
                "description": "LD branch open/close marker pair; pairing uses reference ids, not edges.",
                "variants": ["open", "close"],
                "ports": [
                    {"id": "input", "direction": "input", "description": "Branch entry."},
                    {"id": "output-right", "direction": "output", "description": "Branch series exit."},
                    {"id": "input-top", "direction": "input", "description": "Parallel upper entry."},
                    {"id": "output-top", "direction": "output", "description": "Parallel upper exit."},
                    {"id": "input-down", "direction": "input", "description": "Parallel lower entry."},
                    {"id": "output-down", "direction": "output", "description": "Parallel lower exit."},
                ],
                "required_metadata": [
                    "id",
                    "type",
                    "data.type",
                    "data.parallelOpenReference",
                    "data.parallelCloseReference",
                ],
            },
        ],
        "connection_rules": [
            "Edges connect source node+handle to target node+handle with deterministic ids.",
            "Handle type source may only originate an edge; type target only terminates one.",
            "Power rails are fixed left-rail/right-rail nodes; rung edges start left and end right.",
            "Contact and coil handles are fixed ids input/output.",
            "Block pin handles use formal parameter names (for example IN, PT, Q, ET).",
            "LD has no free-form drag-connect; edges are rewritten programmatically on insert.",
            "Parallel branches pair via data.parallelOpenReference / data.parallelCloseReference.",
            "LD pin-variable boxes bind through data.block.handleId to the owner block pin.",
        ],
        "evidence": [
            "e2e/fixtures/function-block-instance/main_ld.ld",
            "src/middleware/shared/ports/flow-schemas.ts",
            "src/frontend/store/slices/ladder/types.ts",
            "src/frontend/utils/graphical/placement-elements.ts",
            "src/backend/shared/transpilers/st-transpiler/walker/ld.ts",
            "src/middleware/shared/utils/ladder-layout/structure.ts",
        ],
    }


def _fbd_vocabulary() -> GraphicalVocabulary:
    return {
        "language": "fbd",
        "body_shape": '{"name": string, "rung": {"comment": string, "nodes": Node[], "edges": Edge[]}}',
        "nodes": [
            {
                "kind": "block",
                "description": "Function or function-block instance node.",
                "variants": ["function", "function-block", "function-block-instance", "generic"],
                "ports": [
                    {"id": "EN", "direction": "input", "description": "Optional execution enable pin."},
                    {"id": "ENO", "direction": "output", "description": "Optional execution done pin."},
                ],
                "required_metadata": [
                    "id",
                    "type",
                    "data.variant.name",
                    "data.variant.type",
                    "data.variable.name",
                    "data.numericId",
                    "data.executionOrder",
                ],
            },
            {
                "kind": "input-variable",
                "description": "Source variable box feeding block ports.",
                "variants": ["input-variable"],
                "ports": [
                    {
                        "id": "output-variable",
                        "direction": "output",
                        "description": "Value source out.",
                    },
                ],
                "required_metadata": ["id", "type", "data.variable.name", "data.variant"],
            },
            {
                "kind": "output-variable",
                "description": "Sink variable box receiving block port values.",
                "variants": ["output-variable"],
                "ports": [
                    {"id": "input-variable", "direction": "input", "description": "Value sink in handle."},
                ],
                "required_metadata": ["id", "type", "data.variable.name", "data.variant"],
            },
            {
                "kind": "inout-variable",
                "description": "Bidirectional variable box; accepts one edge on the in-out pin.",
                "variants": ["inout-variable"],
                "ports": [
                    {"id": "input-variable", "direction": "input", "description": "Value sink in handle."},
                    {
                        "id": "output-variable",
                        "direction": "output",
                        "description": "Value source out.",
                    },
                ],
                "required_metadata": ["id", "type", "data.variable.name", "data.variant"],
            },
            {
                "kind": "connector",
                "description": "Wire jumper entry matched to a continuation by label.",
                "variants": ["connector"],
                "ports": [
                    {"id": "input", "direction": "input", "description": "Jumper in."},
                ],
                "required_metadata": ["id", "type", "data.variable.name"],
            },
            {
                "kind": "continuation",
                "description": "Wire jumper exit paired with a connector by label.",
                "variants": ["continuation"],
                "ports": [
                    {"id": "output", "direction": "output", "description": "Jumper out."},
                ],
                "required_metadata": ["id", "type", "data.variable.name"],
            },
            {
                "kind": "comment",
                "description": "Comment node with no electrical connection.",
                "variants": [],
                "ports": [],
                "required_metadata": ["id", "type", "data.content"],
            },
        ],
        "connection_rules": [
            "The single FBD rung holds nodes and edges (dataflow, not power flow).",
            "Edges connect source node+handle to target node+handle.",
            "Block pin handles use formal parameter names from data.variant.variables.",
            "input-variable uses source handle output-variable; output-variable uses input-variable.",
            "connector uses target handle input; continuation uses source handle output.",
            "Connector and continuation pair by data.variable.name label, not by an edge.",
            "VAR_IN_OUT target pins accept exactly one edge.",
            "Missing data.variant on a block node causes the native walker to skip the node.",
        ],
        "evidence": [
            "e2e/fixtures/function-block-instance/main_fbd.fbd",
            "src/middleware/shared/ports/flow-schemas.ts",
            "src/frontend/store/slices/fbd/types.ts",
            "src/frontend/utils/graphical/placement-elements.ts",
            "src/backend/shared/transpilers/st-transpiler/walker/fbd.ts",
            "src/frontend/store/slices/shared/utils.ts",
        ],
    }


def get_supported_languages() -> SupportedLanguagesResult:
    """Return the pinned OpenPLC language and capability matrix.

    The matrix distinguishes native recognition, loading, saving, editing,
    compilation, runtime qualification, MCP inspection, and MCP mutation.
    Runtime behavioral qualification is reported as NOT_YET_QUALIFIED for this
    offline feature.
    """
    native = _native_vocabulary()
    definitions: dict[str, NativeLanguage] = native["languages"]
    languages: list[LanguageCapability] = [
        _language(
            language_id="st",
            display_name="Structured Text",
            body_kind="textual",
            **definitions["st"],
            recognition="supported",
            loading="supported",
            saving="supported",
            editing="supported",
            compilation="supported",
            mcp_inspection="supported",
            mcp_mutation="supported",
            cli_create="supported",
            compilation_notes=(
                "Canonical ST input to the STruC++ pipeline for OpenPLC Runtime v4."
            ),
            unsupported_reasons=[],
            evidence=_TEXTUAL_EVIDENCE,
        ),
        _language(
            language_id="il",
            display_name="Instruction List",
            body_kind="textual",
            **definitions["il"],
            recognition="supported",
            loading="supported",
            saving="supported",
            editing="supported",
            compilation="supported",
            mcp_inspection="supported",
            mcp_mutation="partial",
            cli_create="supported",
            compilation_notes=(
                "IL bodies are emitted into the ST stream before STruC++ compilation."
            ),
            unsupported_reasons=["D4 draft: creation and field edits only; lifecycle incomplete."],
            evidence=_TEXTUAL_EVIDENCE,
        ),
        _language(
            language_id="ld",
            display_name="Ladder Diagram",
            body_kind="graphical",
            **definitions["ld"],
            recognition="supported",
            loading="supported",
            saving="supported",
            editing="supported",
            compilation="supported",
            mcp_inspection="supported",
            mcp_mutation="partial",
            cli_create="supported",
            compilation_notes="LD rung graphs are transpiled to ST before STruC++.",
            unsupported_reasons=["D4 draft: limited graph-spec authoring; full lifecycle incomplete."],
            evidence=_GRAPHICAL_EVIDENCE,
        ),
        _language(
            language_id="fbd",
            display_name="Function Block Diagram",
            body_kind="graphical",
            **definitions["fbd"],
            recognition="supported",
            loading="supported",
            saving="supported",
            editing="supported",
            compilation="supported",
            mcp_inspection="supported",
            mcp_mutation="partial",
            cli_create="supported",
            compilation_notes="FBD graphs are transpiled to ST before STruC++.",
            unsupported_reasons=["D4 draft: limited graph-spec authoring; full lifecycle incomplete."],
            evidence=_GRAPHICAL_EVIDENCE,
        ),
        _language(
            language_id="python",
            display_name="Python",
            body_kind="hybrid",
            **definitions["python"],
            recognition="supported",
            loading="supported",
            saving="supported",
            editing="partial",
            compilation="partial",
            mcp_inspection="supported",
            mcp_mutation="partial",
            cli_create="unsupported",
            compilation_notes=(
                "Python FBs lower to an ST stub plus shared-memory bridge on Runtime v4; "
                "Arduino-CLI targets reject Python function blocks."
            ),
            unsupported_reasons=[
                "Not a CLI create language.",
                "Function-block POU kind only in native UI/constants.",
                "D4 draft: POU creation and selected field edits only; full lifecycle is incomplete.",
                "Dynamic Python references are not semantically resolved by the MCP.",
            ],
            evidence=_HYBRID_EVIDENCE
            + [
                "src/middleware/shared/utils/target-capabilities/presets.ts",
                "e2e/fixtures/python-blocks/pous/function-blocks/PyStats.py",
            ],
        ),
        _language(
            language_id="cpp",
            display_name="C/C++",
            body_kind="hybrid",
            **definitions["cpp"],
            recognition="supported",
            loading="supported",
            saving="supported",
            editing="partial",
            compilation="supported",
            mcp_inspection="supported",
            mcp_mutation="partial",
            cli_create="unsupported",
            compilation_notes=(
                "C++ FBs lower to an ST external stub; original source is compiled into "
                "the Runtime v4 firmware bundle. Requires setup() and loop()."
            ),
            unsupported_reasons=[
                "Not a CLI create language.",
                "Function-block POU kind only in native UI/constants.",
                "D4 draft: POU creation and selected field edits only; full lifecycle is incomplete.",
                "Dynamic C++ references are not semantically resolved by the MCP.",
            ],
            evidence=_HYBRID_EVIDENCE
            + [
                "src/frontend/utils/cpp/validateCppCode.ts",
                "e2e/fixtures/cpp-compile-error/pous/function-blocks/cpp_fb.cpp",
            ],
        ),
        _language(
            language_id="sfc",
            display_name="Sequential Function Chart",
            body_kind="graphical",
            **definitions["sfc"],
            recognition="stub",
            loading="unsupported",
            saving="unsupported",
            editing="stub",
            compilation="unsupported",
            mcp_inspection="unsupported",
            mcp_mutation="unsupported",
            cli_create="unsupported",
            compilation_notes=(
                "Upstream rejects SFC in the compile schema ('SFC support is under development')."
            ),
            unsupported_reasons=[
                "No mapped file extension in LANGUAGE_TO_EXTENSION.",
                "serializePouToText throws for sfc.",
                "SFC editor component is a stub.",
                "Placement elements for SFC are empty.",
                "PLCopen importer skips SFC bodies.",
                "Transpiler treats SFC as not ported (ST passthrough only).",
                "CLI create --language sfc fails when writing the default POU.",
            ],
            evidence=_SFC_EVIDENCE,
        ),
    ]

    return {
        "upstream": {
            "repository": "https://github.com/Autonomy-Logic/openplc-editor",
            "commit": _UPSTREAM_COMMIT,
            "version": _UPSTREAM_VERSION,
        },
        "validation_target": _VALIDATION_TARGET,
        "languages": languages,
        "graphical_vocabulary": _qualified_graphical_vocabulary(native),
        "notes": [
            "Compilation lowers ST/IL/LD/FBD/Python/C++ toward ST → STruC++; source-language "
            "capability does not imply an independent compiler frontend.",
            "Runtime behavioral qualification is NOT_YET_QUALIFIED for this offline feature.",
            "D4 draft: guarded creation and field edits, limited graph-spec authoring; lifecycle incomplete.",
            "Native language constants, file mappings, node schemas and placement catalog "
            "are checked at inspection.",
            "SFC is recognized as an upstream identifier but is not a supported current-format "
            "POU body for load, save, MCP inspection, or real compilation.",
        ],
    }


def require_language(language_id: str) -> LanguageCapability:
    """Return one language entry or raise a tool error for an unknown id."""
    if not language_id.strip():
        raise ToolError("language must not be empty")
    result = get_supported_languages()
    needle = language_id.strip().lower()
    for language in result["languages"]:
        if language["id"] == needle:
            return language
    raise ToolError(f'Unknown language: "{language_id}"')
