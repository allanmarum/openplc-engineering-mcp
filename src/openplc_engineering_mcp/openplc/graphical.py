"""Domain graph extraction for native LD and FBD POU bodies."""

import json
import re
from typing import Any, Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

BodyKind = Literal["textual", "hybrid", "graphical"]


class GraphPort(TypedDict):
    id: str
    direction: Literal["input", "output"]


class GraphNode(TypedDict):
    id: str
    kind: str
    variant: str | None
    label: str | None
    block_type: str | None
    instance_name: str | None
    pins: list[str]
    ports: list[GraphPort]


class GraphEdge(TypedDict):
    id: str
    source: str
    source_port: str
    target: str
    target_port: str


class GraphRung(TypedDict):
    id: str
    comment: str | None
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class DomainGraph(TypedDict):
    language: str
    rungs: list[GraphRung]
    incomplete_reason: str | None


class POUEnvelope(TypedDict):
    documentation: str | None
    return_type: str | None
    body_kind: BodyKind
    body_text: str | None
    graph: DomainGraph | None
    analysis_completeness: Literal["complete", "partial", "unsupported"]
    analysis_limitations: list[str]


_DOCUMENTATION_RE = re.compile(r"^[\s\ufeff]*\(\*\s*(.*?)\s*\*\)\s*\n", re.DOTALL)
_DECLARATION_RE = re.compile(
    r"^[\s\ufeff]*(PROGRAM|FUNCTION_BLOCK|FUNCTION)\s+(\w+)(?:\s*:\s*(\w+))?",
    re.IGNORECASE,
)
_GRAPHICAL_BODY_START_RE = re.compile(r"^\{", re.MULTILINE)
_VAR_START_RE = re.compile(
    r"^\s*(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_EXTERNAL|VAR_TEMP|VAR_GLOBAL|VAR)\b",
    re.IGNORECASE | re.MULTILINE,
)


def _strip_documentation(content: str) -> tuple[str, str | None]:
    match = _DOCUMENTATION_RE.match(content)
    if match is None:
        return content, None
    return content[match.end() :], match.group(1).strip() or None


def _find_end_keyword(content: str, pou_type: str) -> str:
    return {
        "program": "END_PROGRAM",
        "function-block": "END_FUNCTION_BLOCK",
        "function": "END_FUNCTION",
    }[pou_type]


def _declaration(content: str, pou_type: str, pou_name: str) -> tuple[str, str | None, int]:
    remaining, documentation = _strip_documentation(content)
    keyword = {
        "program": "PROGRAM",
        "function-block": "FUNCTION_BLOCK",
        "function": "FUNCTION",
    }[pou_type]
    match = _DECLARATION_RE.match(remaining)
    if match is None or match.group(1).upper() != keyword.upper():
        raise ToolError(f'Could not parse POU declaration for "{pou_name}"')
    if match.group(2) != pou_name:
        raise ToolError(f'POU declaration name mismatch for "{pou_name}"')
    return_type = match.group(3) if match.group(3) else None
    if pou_type == "function" and return_type is None:
        raise ToolError(f'Function "{pou_name}" must declare a return type')
    return remaining, documentation, match.end()


def _split_body_and_variables(
    remaining: str,
    declaration_end: int,
    pou_type: str,
    language: str,
) -> tuple[str | None, str]:
    """Return (variables_text, body_text)."""
    end_keyword = _find_end_keyword("", pou_type)
    # The native hybrid parser strips only the trailing END keyword. An
    # occurrence inside Python/C++ source is not the envelope terminator.
    end_pattern = rf"\b{end_keyword}\b"
    if language in ("python", "cpp"):
        end_pattern += r"\s*\Z"
    end_match = re.search(end_pattern, remaining[declaration_end:], re.IGNORECASE)
    if end_match is None:
        raise ToolError(f"POU is missing {end_keyword}")
    after_decl = declaration_end
    end_index = declaration_end + end_match.start()
    region = remaining[after_decl:end_index]

    var_start = _VAR_START_RE.search(region)
    if var_start is None:
        return None, region.strip("\r\n")

    # Graphical bodies start at column-0 '{' after declarations.
    graphical = (
        _GRAPHICAL_BODY_START_RE.search(region, var_start.start())
        if language in ("ld", "fbd")
        else None
    )
    if graphical is not None:
        variables = region[var_start.start() : graphical.start()].rstrip("\r\n")
        body = region[graphical.start() :].strip("\r\n")
        return variables, body

    # Textual/hybrid: body after last END_VAR, or after var start if none.
    end_vars = list(re.finditer(r"\bEND_VAR\b", region, re.IGNORECASE))
    if end_vars:
        last = end_vars[-1]
        variables = region[var_start.start() : last.end()]
        body = region[last.end() :].strip("\r\n")
        return variables, body

    # Unterminated or empty interface: treat remaining as body after var keyword line.
    line_end = region.find("\n", var_start.start())
    if line_end == -1:
        return region[var_start.start() :], ""
    return region[var_start.start() :], region[line_end + 1 :].strip("\r\n")


def _node_ports(node: dict[str, Any]) -> list[GraphPort]:
    ports: list[GraphPort] = []
    raw_data = node.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    handles = data.get("handles")
    seen: set[str] = set()
    if isinstance(handles, list):
        for handle in handles:
            if not isinstance(handle, dict):
                continue
            handle_id = handle.get("id")
            position = handle.get("position")
            handle_type = handle.get("type")
            if not isinstance(handle_id, str) or handle_id in seen:
                continue
            if position == "left" or handle_type == "target":
                handle_direction: Literal["input", "output"] = "input"
            elif position == "right" or handle_type == "source":
                handle_direction = "output"
            else:
                continue
            ports.append({"id": handle_id, "direction": handle_direction})
            seen.add(handle_id)

    node_type = node.get("type")
    # Native FBD leaf handle ids differ from generic input/output.
    if node_type == "input-variable" and "output-variable" not in seen:
        ports.append({"id": "output-variable", "direction": "output"})
        seen.add("output-variable")
    if node_type in ("output-variable", "inout-variable") and "input-variable" not in seen:
        ports.append({"id": "input-variable", "direction": "input"})
        seen.add("input-variable")
    if node_type == "inout-variable" and "output-variable" not in seen:
        ports.append({"id": "output-variable", "direction": "output"})
        seen.add("output-variable")
    if node_type == "connector" and "input" not in seen:
        ports.append({"id": "input", "direction": "input"})
        seen.add("input")
    if node_type == "continuation" and "output" not in seen:
        ports.append({"id": "output", "direction": "output"})
        seen.add("output")
    if node_type == "powerRail":
        variant = data.get("variant")
        rail = "left-rail" if variant in (None, "left") else "right-rail"
        if rail not in seen:
            ports.append(
                {
                    "id": rail,
                    "direction": "output" if rail == "left-rail" else "input",
                }
            )
            seen.add(rail)
    if node_type in ("contact", "coil", "variable"):
        for handle_id, leaf_direction in (("input", "input"), ("output", "output")):
            if handle_id not in seen:
                ports.append({"id": handle_id, "direction": leaf_direction})  # type: ignore[dict-item]
                seen.add(handle_id)
    return ports


def _pins_from_node(node: dict[str, Any]) -> list[str]:
    pins: list[str] = []
    data = node.get("data") if isinstance(node.get("data"), dict) else {}
    handles = data.get("handles") if isinstance(data, dict) else None
    if isinstance(handles, list):
        for handle in handles:
            if isinstance(handle, dict) and isinstance(handle.get("id"), str):
                handle_id = handle["id"]
                if handle_id not in ("input", "output", "left-rail", "right-rail") and handle_id not in pins:
                    pins.append(handle_id)
    return pins


def _normalize_node(node: object) -> GraphNode | None:
    if not isinstance(node, dict):
        return None
    node_id = node.get("id")
    node_type = node.get("type")
    if not isinstance(node_id, str) or not isinstance(node_type, str):
        return None

    raw_data = node.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    variant = data.get("variant")
    variant_str: str | None
    if isinstance(variant, str):
        variant_str = variant or None
    elif isinstance(variant, dict):
        variant_str = None
    else:
        variant_str = None

    label: str | None = None
    block_type: str | None = None
    instance_name: str | None = None

    variable = data.get("variable")
    if isinstance(variable, dict) and isinstance(variable.get("name"), str):
        label = variable["name"]
        instance_name = variable["name"]

    # Contact/coil variants may live on data.variant; block type on data.variant.name.
    if isinstance(variant, dict):
        if isinstance(variant.get("name"), str):
            block_type = variant["name"]
        if isinstance(variant.get("type"), str):
            block_type = variant["type"]

    # Fallback block kind/type fields used by walkers.
    block = data.get("block")
    if isinstance(block, dict):
        if isinstance(block.get("kind"), str) and block_type is None:
            block_type = block["kind"]
        if block_type is None and isinstance(block.get("type"), str):
            block_type = block["type"]

    # LD block node: data.variant is often a string name of the block type when not instance.
    if node_type == "block" and block_type is None and isinstance(variant, str):
        block_type = variant

    # Nested variant signature on block data.
    if node_type == "block":
        nested = data.get("variant")
        if isinstance(nested, dict) and isinstance(nested.get("name"), str):
            block_type = nested["name"]

    return {
        "id": node_id,
        "kind": node_type,
        "variant": variant_str,
        "label": label,
        "block_type": block_type,
        "instance_name": instance_name,
        "pins": _pins_from_node(node),
        "ports": _node_ports(node),
    }


def _normalize_edge(edge: object) -> GraphEdge | None:
    if not isinstance(edge, dict):
        return None
    edge_id = edge.get("id")
    source = edge.get("source")
    target = edge.get("target")
    source_handle = edge.get("sourceHandle")
    target_handle = edge.get("targetHandle")
    if not all(isinstance(value, str) for value in (source, target, source_handle, target_handle)):
        return None
    assert isinstance(source, str)
    assert isinstance(target, str)
    assert isinstance(source_handle, str)
    assert isinstance(target_handle, str)
    return {
        "id": edge_id if isinstance(edge_id, str) else f"{source}->{target}",
        "source": source,
        "source_port": source_handle,
        "target": target,
        "target_port": target_handle,
    }


def _normalize_rung(rung: object, fallback_id: str) -> GraphRung:
    if not isinstance(rung, dict):
        return {"id": fallback_id, "comment": None, "nodes": [], "edges": []}
    rung_id = rung.get("id")
    if not isinstance(rung_id, str):
        rung_id = fallback_id
    comment = rung.get("comment")
    nodes_raw = rung.get("nodes")
    edges_raw = rung.get("edges")
    nodes: list[GraphNode] = []
    if isinstance(nodes_raw, list):
        for node in nodes_raw:
            normalized = _normalize_node(node)
            if normalized is not None:
                nodes.append(normalized)
    edges: list[GraphEdge] = []
    if isinstance(edges_raw, list):
        for edge in edges_raw:
            normalized = _normalize_edge(edge)
            if normalized is not None:
                edges.append(normalized)
    return {
        "id": rung_id,
        "comment": comment if isinstance(comment, str) and comment else None,
        "nodes": nodes,
        "edges": edges,
    }


def parse_pou_envelope(content: str, pou_type: str, pou_name: str, language: str) -> POUEnvelope:
    """Parse a current-format POU source into a common structured representation.

    Preserves exact content externally (caller keeps content/content_hash). This
    function only derives structured fields and never mutates the source.
    """
    if language in ("st", "il"):
        body_kind: BodyKind = "textual"
    elif language in ("python", "cpp"):
        body_kind = "hybrid"
    elif language in ("ld", "fbd"):
        body_kind = "graphical"
    else:
        return {
            "documentation": None,
            "return_type": None,
            "body_kind": "textual",
            "body_text": None,
            "graph": None,
            "analysis_completeness": "unsupported",
            "analysis_limitations": [f'Language "{language}" is not supported for structured inspection.'],
        }

    remaining, documentation, decl_end = _declaration(content, pou_type, pou_name)
    _variables_text, body_text = _split_body_and_variables(remaining, decl_end, pou_type, language)

    limitations: list[str] = []
    graph: DomainGraph | None = None

    if body_kind == "graphical":
        try:
            raw = json.loads(body_text) if body_text.strip() else None
        except json.JSONDecodeError as exc:
            raise ToolError(f'Could not parse graphical body for POU "{pou_name}": {exc.msg}') from exc
        if raw is None:
            raw = {} if language == "ld" else {"rung": {"nodes": [], "edges": []}}
        if not isinstance(raw, dict):
            raise ToolError(f'Graphical body for POU "{pou_name}" must be a JSON object')

        rungs: list[GraphRung] = []
        incomplete: str | None = None
        if language == "ld":
            raw_rungs = raw.get("rungs")
            if raw_rungs is None:
                incomplete = "LD body is missing rungs"
                raw_rungs = []
            if not isinstance(raw_rungs, list):
                raise ToolError(f'LD body for POU "{pou_name}" rungs must be an array')
            for index, rung in enumerate(raw_rungs):
                rungs.append(_normalize_rung(rung, f"rung-{index}"))
        else:
            rung = raw.get("rung")
            if rung is None:
                incomplete = "FBD body is missing rung"
                rung = {}
            if not isinstance(rung, dict):
                raise ToolError(f'FBD body for POU "{pou_name}" rung must be an object')
            rungs.append(_normalize_rung(rung, "rung-0"))

        # Preserve unknown upstream fields: they remain in content/content_hash.
        unknown_keys = sorted(
            key for key in raw if key not in (("name", "rungs") if language == "ld" else ("name", "rung"))
        )
        if unknown_keys:
            limitations.append(
                "Unknown upstream graphical fields preserved in content but not modeled: "
                + ", ".join(unknown_keys)
            )

        graph = {
            "language": language,
            "rungs": rungs,
            "incomplete_reason": incomplete,
        }
        completeness: Literal["complete", "partial", "unsupported"] = (
            "partial" if incomplete or limitations else "complete"
        )
        if incomplete:
            limitations.append(incomplete)
    elif body_kind == "hybrid":
        limitations.append(
            f"{language} body text is returned; dynamic references are not semantically resolved."
        )
        completeness = "partial"
    else:
        completeness = "complete"

    return {
        "documentation": documentation,
        "return_type": (
            _declaration_return_type(content, pou_type, pou_name) if pou_type == "function" else None
        ),
        "body_kind": body_kind,
        "body_text": body_text,
        "graph": graph,
        "analysis_completeness": completeness,
        "analysis_limitations": limitations,
    }


def _declaration_return_type(content: str, pou_type: str, pou_name: str) -> str | None:
    if pou_type != "function":
        return None
    remaining, _, _ = _declaration(content, pou_type, pou_name)
    match = _DECLARATION_RE.match(remaining)
    if match is None:
        return None
    return match.group(3)
