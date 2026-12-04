"""Conservative project-wide reference, dependency, and symbol search."""

import re
from typing import Any, Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.graphical import DomainGraph, parse_pou_envelope
from openplc_engineering_mcp.openplc.lexical import find_identifier_occurrences
from openplc_engineering_mcp.openplc.pous import PouInfo, read_pou
from openplc_engineering_mcp.openplc.project import load_project_document
from openplc_engineering_mcp.openplc.variables import list_global_variables, list_variables

ReferenceKind = Literal[
    "call",
    "instantiate",
    "type",
    "read",
    "write",
    "qualified_read",
    "qualified_write",
    "graph_node",
    "task_program",
    "io_location",
    "unresolved",
]
ResolutionStatus = Literal["resolved", "ambiguous", "unresolved", "unsupported"]
Completeness = Literal["complete", "partial"]


class ReferenceSite(TypedDict):
    pou_name: str
    pou_language: str
    kind: ReferenceKind
    line: int | None
    column: int | None
    node_id: str | None
    rung_id: str | None
    scope: str
    resolution: ResolutionStatus
    notes: list[str]


class FindReferencesResult(TypedDict):
    target: dict[str, str]
    direction: Literal["incoming", "outgoing", "both"]
    references: list[ReferenceSite]
    completeness: Completeness
    limitations: list[str]


class DependencyEdge(TypedDict):
    source: str
    target: str
    kind: ReferenceKind
    site: ReferenceSite


class GetDependenciesResult(TypedDict):
    root: dict[str, str]
    dependencies: list[DependencyEdge]
    reverse_dependencies: list[DependencyEdge]
    completeness: Completeness
    limitations: list[str]


class SearchMatch(TypedDict):
    kind: str
    name: str
    qualified_name: str
    detail: dict[str, Any]


class SearchSymbolsResult(TypedDict):
    query: str
    matches: list[SearchMatch]
    completeness: Completeness
    limitations: list[str]


def _casefold_equal(left: str, right: str) -> bool:
    return left.casefold() == right.casefold()


def _token_matches(token_text: str, name: str) -> bool:
    return _casefold_equal(token_text, name)


def _body_text_for_language(content: str, language: str, pou_type: str, pou_name: str) -> str:
    if language in ("ld", "fbd", "st", "il", "python", "cpp"):
        envelope = parse_pou_envelope(content, pou_type, pou_name, language)
        if envelope["body_text"] is not None:
            return envelope["body_text"]
        return content
    return content


def _scan_textual_references(
    *,
    pou_name: str,
    language: str,
    content: str,
    body_text: str,
    target_name: str,
    target_kind: str | None,
    direction: str,
) -> list[ReferenceSite]:
    """Find identifier occurrences of target in a textual/hybrid body."""
    del direction  # textual scan is direction-agnostic at site level
    sites: list[ReferenceSite] = []
    # Scan full content for declaration sites and body for uses.
    # Prefer body-only for "use" sites; declaration lines are handled by callers.
    occurrences = find_identifier_occurrences(body_text, target_name)
    notes: list[str] = []
    if language in ("python", "cpp"):
        notes.append("Dynamic host-language references are not resolved; occurrences are lexical only.")

    pou_variables: set[str] = set()
    # Local scope detection is done by caller when needed; here we mark unresolved unless
    # the name is a known project symbol passed via target_kind resolution elsewhere.
    for occurrence in occurrences:
        sites.append(
            {
                "pou_name": pou_name,
                "pou_language": language,
                "kind": "unresolved" if language in ("python", "cpp") else "read",
                "line": occurrence.line,
                "column": occurrence.column,
                "node_id": None,
                "rung_id": None,
                "scope": "body",
                "resolution": "unsupported" if language in ("python", "cpp") else "unresolved",
                "notes": notes,
            }
        )
    del pou_variables
    del target_kind
    return sites


def _graph_sites(
    *,
    pou_name: str,
    language: str,
    graph: DomainGraph | dict[str, Any] | None,
    target_name: str,
) -> list[ReferenceSite]:
    if graph is None:
        return []
    sites: list[ReferenceSite] = []
    for rung in graph.get("rungs", []):
        rung_id = rung.get("id")
        for node in rung.get("nodes", []):
            node_id = node.get("id")
            label = node.get("label")
            instance_name = node.get("instance_name")
            block_type = node.get("block_type")
            kind = node.get("kind")
            matched = False
            relation: ReferenceKind = "graph_node"
            resolution: ResolutionStatus = "resolved"
            notes: list[str] = []

            if label and _casefold_equal(str(label), target_name):
                matched = True
                if kind in ("contact", "coil"):
                    relation = "read" if kind == "contact" else "write"
                elif kind in ("variable", "input-variable", "output-variable"):
                    relation = "read"
                else:
                    relation = "read"
            if instance_name and _casefold_equal(str(instance_name), target_name):
                matched = True
                relation = "instantiate"
            if block_type and _casefold_equal(str(block_type), target_name):
                matched = True
                relation = "call"

            if not matched:
                continue

            if language in ("python", "cpp"):
                resolution = "unsupported"

            sites.append(
                {
                    "pou_name": pou_name,
                    "pou_language": language,
                    "kind": relation,
                    "line": None,
                    "column": None,
                    "node_id": node_id if isinstance(node_id, str) else None,
                    "rung_id": rung_id if isinstance(rung_id, str) else None,
                    "scope": "graph",
                    "resolution": resolution,
                    "notes": notes,
                }
            )
    return sites


def _classify_st_use(line_text: str, column: int) -> ReferenceKind:
    """Classify a textual occurrence as call, read, or write from its line context only."""
    prefix = line_text[: max(column - 1, 0)]
    after = line_text[max(column - 1, 0) :]
    stripped_after = after.lstrip()
    assign_index = prefix.find(":=")
    if stripped_after.startswith("("):
        if assign_index != -1:
            # Identifier is on the left of := — unusual with immediate '(', treat as write target.
            return "write"
        return "call"
    if assign_index != -1:
        return "write"
    return "read"


def find_references(
    project_path: str,
    symbol_name: str,
    *,
    symbol_kind: str | None = None,
    direction: str = "incoming",
    pou_name: str | None = None,
) -> FindReferencesResult:
    """Find references to a project symbol with explicit resolution status.

    ``direction``:
    - ``incoming``: sites in other POUs that mention the symbol (default).
    - ``outgoing``: sites inside ``pou_name`` that mention other project symbols
      (requires ``pou_name``).
    - ``both``: incoming sites plus, when ``pou_name`` is set, outgoing sites.

    Uncertainty is scoped to the queried symbol. Unrelated opaque constructs do
    not invalidate proven lexical/graph matches.
    """
    if not symbol_name.strip():
        raise ToolError("symbol_name must not be empty")
    if direction not in ("incoming", "outgoing", "both"):
        raise ToolError('direction must be "incoming", "outgoing", or "both"')
    if direction in ("outgoing", "both") and not (pou_name and pou_name.strip()):
        raise ToolError('pou_name is required when direction is "outgoing" or "both"')

    limitations: list[str] = [
        "Reference analysis is conservative and lexical/graph based; it is not a full IEC type checker.",
        "Python and C++ dynamic references are classified unsupported/unresolved.",
        "Library-provided symbols without installed .stlib signatures resolve only when the "
        "name matches a project or built-in identifier.",
    ]

    # Build project symbol index for resolution.
    _, _, _, project = load_project_document(project_path)
    project_pou_names: set[str] = set()
    from openplc_engineering_mcp.openplc.pous import list_pous

    pous = list_pous(project_path)
    for pou in pous:
        project_pou_names.add(pou["name"])

    data_type_names = {item["name"] for item in list_datatypes(project_path)}
    global_names = {item["name"] for item in list_global_variables(project_path)}
    gvl_names: set[str] = set()
    data = project.get("data")
    if isinstance(data, dict):
        lists = data.get("globalVariableLists")
        if isinstance(lists, list):
            for entry in lists:
                if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                    gvl_names.add(entry["name"])

    # Resolve target identity.
    target_case = symbol_name.strip()
    resolution: ResolutionStatus = "unresolved"
    target_kind = symbol_kind or "auto"
    candidates: list[str] = []
    if any(_casefold_equal(target_case, name) for name in project_pou_names):
        candidates.append("pou")
    if any(_casefold_equal(target_case, name) for name in data_type_names):
        candidates.append("data_type")
    if any(_casefold_equal(target_case, name) for name in global_names):
        candidates.append("global_variable")
    if any(_casefold_equal(target_case, name) for name in gvl_names):
        candidates.append("global_variable_list")

    # Built-ins and elementary types count as known targets for call references.
    from openplc_engineering_mcp.openplc.symbols import (
        _BUILTIN_FUNCTION_BLOCKS,
        _BUILTIN_FUNCTIONS,
        _ELEMENTARY_TYPES,
    )

    if any(_casefold_equal(target_case, name) for name in _BUILTIN_FUNCTIONS):
        candidates.append("builtin_function")
    if any(_casefold_equal(target_case, name) for name in _BUILTIN_FUNCTION_BLOCKS):
        candidates.append("builtin_function_block")
    if any(_casefold_equal(target_case, name) for name in _ELEMENTARY_TYPES):
        candidates.append("elementary_type")

    if len(candidates) > 1 and symbol_kind is None:
        resolution = "ambiguous"
    elif len(candidates) == 1:
        resolution = "resolved"
    elif len(candidates) > 1:
        resolution = "resolved"  # kind filter selected one family
    else:
        resolution = "unresolved"

    if symbol_kind is not None and candidates and symbol_kind not in candidates:
        resolution = "unresolved"
        limitations.append(
            f'Symbol kind filter "{symbol_kind}" does not match resolved candidates {candidates}.'
        )

    # Explicit ambiguous case: same name as both POU and data type, no kind filter.
    if symbol_kind is None and len(set(candidates)) > 1:
        resolution = "ambiguous"

    references: list[ReferenceSite] = []

    def consider_pou(pou: PouInfo, *, as_source: bool) -> None:
        nonlocal references
        if pou_name is not None and direction == "incoming":
            # For incoming, skip the defining POU itself for local-only symbols unless global.
            pass
        if direction == "outgoing" and not as_source:
            return
        if direction == "incoming" and as_source and pou_name is None:
            # include all POUs as potential sources
            pass
        if (
            direction == "incoming"
            and as_source
            and pou_name is not None
            and _casefold_equal(pou["name"], pou_name)
        ):
            return

        try:
            content_pou = read_pou(project_path, pou["name"])
        except ToolError:
            return
        language = content_pou["language"]
        content = content_pou["content"]

        if language in ("ld", "fbd"):
            envelope = parse_pou_envelope(content, pou["type"], pou["name"], language)
            graph_sites = _graph_sites(
                pou_name=pou["name"],
                language=language,
                graph=envelope["graph"],
                target_name=target_case,
            )
            if direction in ("incoming", "both"):
                # Filter: incoming means the site mentions the target.
                references.extend(graph_sites)
            if direction in ("outgoing", "both") and as_source:
                # Outgoing from this POU: all graph matches are uses of target.
                references.extend(graph_sites)
            # Also lexical scan of graph JSON is skipped to avoid structural false positives.
            return

        body_text = _body_text_for_language(content, language, pou["type"], pou["name"])
        lexical = _scan_textual_references(
            pou_name=pou["name"],
            language=language,
            content=content,
            body_text=body_text,
            target_name=target_case,
            target_kind=target_kind,
            direction=direction,
        )

        # Refine resolution using project context.
        refined: list[ReferenceSite] = []
        for site in lexical:
            notes = list(site["notes"])
            kind: ReferenceKind = site["kind"]
            site_resolution: ResolutionStatus = site["resolution"]

            if resolution == "ambiguous":
                site_resolution = "ambiguous"
                notes.append("Multiple project symbols share this name; pass symbol_kind to disambiguate.")
            elif resolution == "resolved":
                if symbol_kind in ("pou", None) and any(
                    _casefold_equal(target_case, name) for name in project_pou_names
                ):
                    if site["line"] is not None and site["column"] is not None:
                        lines = body_text.splitlines()
                        line_text = lines[site["line"] - 1] if site["line"] - 1 < len(lines) else ""
                        kind = _classify_st_use(line_text, site["column"])
                        if kind == "read":
                            kind = "call"
                    else:
                        kind = "call"
                    site_resolution = "resolved"
                elif symbol_kind in ("data_type", None) and any(
                    _casefold_equal(target_case, name) for name in data_type_names
                ):
                    kind = "type"
                    site_resolution = "resolved"
                elif symbol_kind in ("global_variable", None) and any(
                    _casefold_equal(target_case, name) for name in global_names
                ):
                    kind = "read"
                    site_resolution = "resolved"
                elif symbol_kind in ("builtin_function", "builtin_function_block", None):
                    # Built-in call sites resolve when name matches.
                    if any(
                        _casefold_equal(target_case, name)
                        for name in (*_BUILTIN_FUNCTIONS, *_BUILTIN_FUNCTION_BLOCKS)
                    ):
                        kind = "call"
                        site_resolution = "resolved"
                elif symbol_kind in ("elementary_type", None) and any(
                    _casefold_equal(target_case, name) for name in _ELEMENTARY_TYPES
                ):
                    kind = "type"
                    site_resolution = "resolved"
            elif resolution == "unresolved":
                site_resolution = "unresolved"
                notes.append("No project definition matched this symbol name.")

            # Shadowing / local scope: if a POU declares a local variable with the same
            # name, references inside that POU are local and do not target the global symbol.
            try:
                local_vars = list_variables(project_path, pou["name"])
            except ToolError:
                local_vars = []
            local_names = {v["name"].casefold() for v in local_vars if v["class"] != "external"}
            if (
                target_case.casefold() in local_names
                and site_resolution == "resolved"
                and symbol_kind in ("global_variable", None)
            ):
                site_resolution = "unresolved"
                notes.append(
                    "POU declares a local variable with the same name; reference may be shadowed."
                )

            refined.append({**site, "kind": kind, "resolution": site_resolution, "notes": notes})
        references.extend(refined)

    if direction in ("incoming", "both"):
        for pou in pous:
            consider_pou(pou, as_source=True)
    if direction in ("outgoing", "both"):
        if pou_name is None:
            raise ToolError('pou_name is required when direction is "outgoing"')
        source = next(
            (item for item in pous if _casefold_equal(item["name"], pou_name)),
            None,
        )
        if source is None:
            raise ToolError(f'POU not found: "{pou_name}"')
        # Avoid duplicating when both already scanned all.
        if direction == "outgoing":
            consider_pou(source, as_source=True)

    # Deduplicate identical sites.
    deduped: list[ReferenceSite] = []
    seen: set[tuple[Any, ...]] = set()
    for site in references:
        key = (
            site["pou_name"],
            site["kind"],
            site["line"],
            site["column"],
            site["node_id"],
            site["rung_id"],
            site["resolution"],
        )
        if key in seen:
            continue
        seen.add(key)
        deduped.append(site)

    deduped.sort(
        key=lambda site: (
            site["pou_name"].casefold(),
            site["line"] or 0,
            site["column"] or 0,
            site["node_id"] or "",
            site["kind"],
        )
    )

    completeness: Completeness = "partial"
    if resolution == "unsupported":
        completeness = "partial"

    return {
        "target": {
            "name": target_case,
            "kind": symbol_kind or (candidates[0] if len(candidates) == 1 else "unknown"),
            "resolution": resolution,
            "candidates": ",".join(sorted(set(candidates))) if candidates else "",
        },
        "direction": direction,  # type: ignore[typeddict-item]
        "references": deduped,
        "completeness": completeness,
        "limitations": limitations,
    }


def get_dependencies(project_path: str, pou_name: str) -> GetDependenciesResult:
    """Return outgoing and incoming project-level dependencies for one POU.

    Dependencies are proven project-symbol relationships only (calls, FB
    instances, type references, global/GVL reads, task program bindings).
    Unresolved opaque constructs are omitted rather than guessed.
    """
    if not pou_name.strip():
        raise ToolError("pou_name must not be empty")

    from openplc_engineering_mcp.openplc.execution import get_execution_configuration
    from openplc_engineering_mcp.openplc.pous import list_pous

    pous = list_pous(project_path)
    source = next((item for item in pous if _casefold_equal(item["name"], pou_name)), None)
    if source is None:
        raise ToolError(f'POU not found: "{pou_name}"')

    limitations: list[str] = [
        "Dependencies are limited to project-resolvable symbols; library internals are not expanded.",
        "Python/C++ dynamic references are not treated as proven dependencies.",
    ]

    # Outgoing: find_references outgoing, then keep only resolved kinds of interest.
    outgoing_raw = find_references(
        project_path,
        source["name"],
        direction="outgoing",
        pou_name=source["name"],
    )

    # Better outgoing extraction: scan this POU for calls to other project POUs/types/globals.
    content = read_pou(project_path, source["name"])
    language = content["language"]
    body_text = _body_text_for_language(
        content["content"], language, source["type"], source["name"]
    )

    data_type_names = {item["name"] for item in list_datatypes(project_path)}
    global_names = {item["name"] for item in list_global_variables(project_path)}
    project_pou_names = {item["name"] for item in pous if not _casefold_equal(item["name"], source["name"])}

    from openplc_engineering_mcp.openplc.symbols import (
        _BUILTIN_FUNCTION_BLOCKS,
        _BUILTIN_FUNCTIONS,
    )

    dependencies: list[DependencyEdge] = []

    def add_edges(names: set[str], kind: ReferenceKind, notes: list[str] | None = None) -> None:
        note_list = notes or []
        for name in sorted(names, key=str.casefold):
            # Find sites for this name inside source POU.
            if language in ("ld", "fbd"):
                envelope = parse_pou_envelope(
                    content["content"], source["type"], source["name"], language
                )
                sites = _graph_sites(
                    pou_name=source["name"],
                    language=language,
                    graph=envelope["graph"],
                    target_name=name,
                )
            else:
                sites = _scan_textual_references(
                    pou_name=source["name"],
                    language=language,
                    content=content["content"],
                    body_text=body_text,
                    target_name=name,
                    target_kind=None,
                    direction="outgoing",
                )
                # Also consider declaration-region occurrences (type references).
                decl_sites = _scan_textual_references(
                    pou_name=source["name"],
                    language=language,
                    content=content["content"],
                    body_text=content["content"],
                    target_name=name,
                    target_kind=None,
                    direction="outgoing",
                )
                # Keep declaration-only sites that are not already in the body.
                body_keys = {(site["line"], site["column"]) for site in sites}
                for site in decl_sites:
                    key = (site["line"], site["column"])
                    if key not in body_keys and site["line"] is not None:
                        # Map full-content line numbers: only keep sites before body start
                        # by checking the line text contains the name outside body.
                        lines = content["content"].splitlines()
                        line_text = lines[site["line"] - 1] if 0 <= site["line"] - 1 < len(lines) else ""
                        if name.casefold() in line_text.casefold():
                            sites.append(site)
                refined: list[ReferenceSite] = []
                for site in sites:
                    line = site["line"]
                    site_kind: ReferenceKind = kind
                    if line is not None and language in ("st", "il"):
                        lines_all = content["content"].splitlines()
                        line_text = lines_all[line - 1] if 0 <= line - 1 < len(lines_all) else ""
                        if kind in ("pou", "call"):
                            site_kind = _classify_st_use(line_text, site["column"] or 1)
                            if site_kind == "write":
                                site_kind = "call"
                            if site_kind == "read" and re.search(
                                rf":\s*{re.escape(name)}\b", line_text, re.IGNORECASE
                            ):
                                site_kind = "type"
                        elif kind == "data_type":
                            site_kind = "type"
                    refined.append(
                        {**site, "kind": site_kind, "resolution": "resolved", "notes": note_list}
                    )
                sites = refined

            for site in sites:
                dependencies.append(
                    {
                        "source": source["name"],
                        "target": name,
                        "kind": site["kind"] if site["kind"] != "unresolved" else kind,
                        "site": site,
                    }
                )

    # Names that actually appear in the body or as declared variable types.
    def present(names: set[str]) -> set[str]:
        found: set[str] = set()
        if language in ("ld", "fbd"):
            envelope = parse_pou_envelope(
                content["content"], source["type"], source["name"], language
            )
            graph = envelope["graph"] or {}
            labels: set[str] = set()
            for rung in graph.get("rungs", []):
                for node in rung.get("nodes", []):
                    for key in ("label", "instance_name", "block_type"):
                        value = node.get(key)
                        if isinstance(value, str):
                            labels.add(value)
            for name in names:
                if any(_casefold_equal(name, label) for label in labels):
                    found.add(name)
        else:
            from openplc_engineering_mcp.openplc.lexical import tokenize_identifiers

            tokens = {token.text.casefold() for token in tokenize_identifiers(body_text)}
            for name in names:
                if name.casefold() in tokens:
                    found.add(name)

        # Declared variable types live in the interface, not only the body.
        try:
            declared = list_variables(project_path, source["name"])
        except ToolError:
            declared = []
        for variable in declared:
            declared_type = variable["type"]
            # Split ARRAY[...] OF T and simple identifiers.
            for name in names:
                if _casefold_equal(name, declared_type) or re.search(
                    rf"\b{re.escape(name)}\b", declared_type, re.IGNORECASE
                ):
                    found.add(name)
        return found

    add_edges(present(project_pou_names), "call")
    add_edges(present(data_type_names), "type")
    add_edges(present(global_names), "read")
    add_edges(present(set(_BUILTIN_FUNCTIONS) | set(_BUILTIN_FUNCTION_BLOCKS)), "call")

    # Reverse edges: other POUs depending on this one.
    reverse: list[DependencyEdge] = []
    for other in pous:
        if _casefold_equal(other["name"], source["name"]):
            continue
        other_content = read_pou(project_path, other["name"])
        other_language = other_content["language"]
        other_body = _body_text_for_language(
            other_content["content"], other_language, other["type"], other["name"]
        )
        if other_language in ("ld", "fbd"):
            envelope = parse_pou_envelope(
                other_content["content"], other["type"], other["name"], other_language
            )
            sites = _graph_sites(
                pou_name=other["name"],
                language=other_language,
                graph=envelope["graph"],
                target_name=source["name"],
            )
        else:
            sites = _scan_textual_references(
                pou_name=other["name"],
                language=other_language,
                content=other_content["content"],
                body_text=other_body,
                target_name=source["name"],
                target_kind="pou",
                direction="incoming",
            )
            refined_sites: list[ReferenceSite] = [
                {
                    **site,
                    "kind": "call",
                    "resolution": "resolved",
                    "notes": [],
                }
                for site in sites
            ]
            sites = refined_sites
        for site in sites:
            reverse.append(
                {
                    "source": other["name"],
                    "target": source["name"],
                    "kind": "call",
                    "site": site,
                }
            )

    # Task/program instance bindings.
    try:
        execution = get_execution_configuration(project_path)
        for instance in execution["program_instances"]:
            if _casefold_equal(instance["program"], source["name"]):
                site: ReferenceSite = {
                    "pou_name": source["name"],
                    "pou_language": language,
                    "kind": "task_program",
                    "line": None,
                    "column": None,
                    "node_id": None,
                    "rung_id": None,
                    "scope": "execution",
                    "resolution": "resolved",
                    "notes": [],
                }
                dependencies.append(
                    {
                        "source": source["name"],
                        "target": instance["name"],
                        "kind": "task_program",
                        "site": site,
                    }
                )
    except ToolError:
        limitations.append("Execution configuration could not be inspected for task bindings.")

    # Deduplicate
    def dedupe(edges: list[DependencyEdge]) -> list[DependencyEdge]:
        seen: set[tuple[Any, ...]] = set()
        out: list[DependencyEdge] = []
        for edge in edges:
            site = edge["site"]
            key = (
                edge["source"],
                edge["target"],
                edge["kind"],
                site["line"],
                site["column"],
                site["node_id"],
            )
            if key in seen:
                continue
            seen.add(key)
            out.append(edge)
        out.sort(
            key=lambda edge: (
                edge["target"].casefold(),
                edge["kind"],
                edge["site"]["line"] or 0,
                edge["site"]["node_id"] or "",
            )
        )
        return out

    dependencies = dedupe(dependencies)
    reverse = dedupe(reverse)
    del outgoing_raw

    return {
        "root": {"name": source["name"], "type": source["type"], "language": source["language"]},
        "dependencies": dependencies,
        "reverse_dependencies": reverse,
        "completeness": "partial",
        "limitations": limitations,
    }


def search_symbols(
    project_path: str,
    query: str,
    *,
    kinds: list[str] | None = None,
    case_sensitive: bool = False,
) -> SearchSymbolsResult:
    """Search project engineering symbols by name/qualified name.

    This is a symbol-name search, not a free-text source grep. Use reference
    tools for body occurrences of a known symbol.
    """
    if not query:
        raise ToolError("query must not be empty")

    from openplc_engineering_mcp.openplc.symbols import list_symbols

    discovered = list_symbols(project_path, kinds=kinds)
    needle = query if case_sensitive else query.casefold()
    matches: list[SearchMatch] = []
    for symbol in discovered["symbols"]:
        name = symbol["name"] if case_sensitive else symbol["name"].casefold()
        qualified = (
            symbol["qualified_name"]
            if case_sensitive
            else symbol["qualified_name"].casefold()
        )
        if needle in name or needle in qualified:
            matches.append(
                {
                    "kind": symbol["kind"],
                    "name": symbol["name"],
                    "qualified_name": symbol["qualified_name"],
                    "detail": symbol["detail"],
                }
            )

    return {
        "query": query,
        "matches": matches,
        "completeness": discovered["completeness"],
        "limitations": discovered["limitations"]
        + ["Symbol-name search only; body text search is intentionally out of scope."],
    }
