"""Domain graph extraction for native LD and FBD POU bodies."""

from typing import Any, Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.native_bridge import invoke_native
from openplc_engineering_mcp.openplc.pou_source import split_source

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

    envelope = split_source(content, pou_type, pou_name, language)
    identity = invoke_native(
        "inspect_pou_header", envelope.header, kind=pou_type, documentation=envelope.documentation,
    )
    if not isinstance(identity, dict) or not {"name", "return_type", "documentation"} <= identity.keys():
        raise ToolError("Invalid native POU header result")
    if identity["name"] != pou_name or identity["return_type"] != envelope.return_type:
        raise ToolError(f'Native POU header differs from persisted identity: "{pou_name}"')
    documentation = identity.get("documentation")
    if documentation is not None and not isinstance(documentation, str):
        raise ToolError("Invalid native POU documentation result")
    body_text = envelope.body.strip("\r\n")

    limitations: list[str] = []
    graph: DomainGraph | None = None

    if body_kind == "graphical":
        try:
            raw = invoke_native("parse_graphical_body", body_text, language=language)
        except ToolError as exc:
            raise ToolError(f'Could not parse graphical body for POU "{pou_name}": {exc}') from exc
        if not isinstance(raw, dict):
            raise ToolError("Invalid native graphical body response")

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
        "return_type": identity["return_type"],
        "body_kind": body_kind,
        "body_text": body_text,
        "graph": graph,
        "analysis_completeness": completeness,
        "analysis_limitations": limitations,
    }
