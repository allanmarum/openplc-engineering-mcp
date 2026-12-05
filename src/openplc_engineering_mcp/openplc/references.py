"""Conservative project-wide reference, dependency, and symbol search."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.graphical import DomainGraph, parse_pou_envelope
from openplc_engineering_mcp.openplc.lexical import blank_trivia, find_identifier_occurrences
from openplc_engineering_mcp.openplc.pous import PouInfo, list_pous, read_pou
from openplc_engineering_mcp.openplc.project import load_project_document
from openplc_engineering_mcp.openplc.symbols import (
    _BUILTIN_FUNCTION_BLOCKS,
    _BUILTIN_FUNCTIONS,
    _ELEMENTARY_TYPES,
)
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


@dataclass
class SymbolIndex:
    """Project symbol identities used by reference resolution."""

    pous: set[str] = field(default_factory=set)
    data_types: set[str] = field(default_factory=set)
    resource_globals: set[str] = field(default_factory=set)
    gvl_names: set[str] = field(default_factory=set)
    gvl_members: dict[str, str] = field(default_factory=dict)
    gvl_members_by_simple: dict[str, list[str]] = field(default_factory=dict)
    builtins: set[str] = field(default_factory=set)
    elementary: set[str] = field(default_factory=set)


def _build_symbol_index(project_path: str, project: dict[str, Any]) -> SymbolIndex:
    index = SymbolIndex()
    for pou in list_pous(project_path):
        index.pous.add(pou["name"])
    for item in list_datatypes(project_path):
        index.data_types.add(item["name"])
    for item in list_global_variables(project_path):
        index.resource_globals.add(item["name"])
    index.builtins.update(_BUILTIN_FUNCTIONS)
    index.builtins.update(_BUILTIN_FUNCTION_BLOCKS)
    index.elementary.update(_ELEMENTARY_TYPES)

    data = project.get("data")
    if not isinstance(data, dict):
        return index
    lists = data.get("globalVariableLists")
    if not isinstance(lists, list):
        return index
    for entry in lists:
        if not isinstance(entry, dict):
            continue
        gvl_name = entry.get("name")
        if not isinstance(gvl_name, str) or not gvl_name.strip():
            continue
        gvl_name = gvl_name.strip()
        index.gvl_names.add(gvl_name)
        variables = entry.get("variables")
        if not isinstance(variables, list):
            continue
        for item in variables:
            if not isinstance(item, dict):
                continue
            member = item.get("name")
            if not isinstance(member, str) or not member.strip():
                continue
            member = member.strip()
            qualified = f"{gvl_name}.{member}"
            index.gvl_members[qualified.casefold()] = qualified
            index.gvl_members_by_simple.setdefault(member.casefold(), []).append(qualified)
    return index


def _candidates_for(index: SymbolIndex, name: str) -> list[str]:
    folded = name.casefold()
    candidates: list[str] = []

    def add_if(condition: bool, kind: str) -> None:
        if condition and kind not in candidates:
            candidates.append(kind)

    add_if(any(folded == item.casefold() for item in index.pous), "pou")
    add_if(any(folded == item.casefold() for item in index.data_types), "data_type")
    add_if(any(folded == item.casefold() for item in index.resource_globals), "global_variable")
    add_if(any(folded == item.casefold() for item in index.gvl_names), "global_variable_list")
    if "." in name:
        add_if(folded in index.gvl_members, "global_variable")
    else:
        add_if(folded in index.gvl_members_by_simple, "global_variable")
    add_if(any(folded == item.casefold() for item in _BUILTIN_FUNCTIONS), "builtin_function")
    add_if(
        any(folded == item.casefold() for item in _BUILTIN_FUNCTION_BLOCKS),
        "builtin_function_block",
    )
    add_if(any(folded == item.casefold() for item in index.elementary), "elementary_type")
    return candidates


def _resolve_target(
    index: SymbolIndex,
    symbol_name: str,
    symbol_kind: str | None,
) -> tuple[ResolutionStatus, list[str], str]:
    target = symbol_name.strip()
    candidates = _candidates_for(index, target)
    folded = target.casefold()

    if "." in target and folded in index.gvl_members:
        canonical = index.gvl_members[folded]
        if symbol_kind is None or symbol_kind == "global_variable":
            return "resolved", candidates or ["global_variable"], canonical

    # Simple name shared by multiple GVL members is ambiguous without qualification.
    if "." not in target and symbol_kind in (None, "global_variable"):
        members = index.gvl_members_by_simple.get(folded, [])
        resource_hit = any(folded == item.casefold() for item in index.resource_globals)
        if len(members) > 1 and not resource_hit:
            return "ambiguous", candidates, target
        if len(members) > 1 and resource_hit:
            return "ambiguous", candidates, target
        if len(members) == 1 and not resource_hit and symbol_kind is None:
            # Unique GVL member: still require qualified access for proof, but the
            # target identity itself is unique.
            return "resolved", candidates or ["global_variable"], members[0]

    if symbol_kind is not None:
        if not candidates:
            return "unresolved", candidates, target
        if symbol_kind not in candidates:
            return "unresolved", candidates, target
        return "resolved", candidates, target

    unique_kinds = sorted(set(candidates))
    if len(unique_kinds) == 1:
        return "resolved", candidates, target
    if len(unique_kinds) > 1:
        return "ambiguous", candidates, target
    return "unresolved", candidates, target


def _body_text_for_language(content: str, language: str, pou_type: str, pou_name: str) -> str:
    if language in ("ld", "fbd", "st", "il", "python", "cpp"):
        envelope = parse_pou_envelope(content, pou_type, pou_name, language)
        if envelope["body_text"] is not None:
            return envelope["body_text"]
        return content
    return content


def _split_statements(blanked: str, *, language: str = "st") -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    depth = 0
    start = 0
    i = 0
    n = len(blanked)
    while i < n:
        char = blanked[i]
        if language == "il" and char == "\n" and depth == 0:
            # IL instructions are line-oriented; blank lines do not split.
            if blanked[start:i].strip():
                spans.append((start, i))
            start = i + 1
            i += 1
            continue
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif char == ";" and depth == 0:
            spans.append((start, i + 1))
            start = i + 1
        i += 1
    if start < n and blanked[start:].strip():
        spans.append((start, n))
    return spans


def _depth_at(blanked: str, end: int) -> int:
    depth = 0
    for i in range(end):
        char = blanked[i]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
    return depth


def _followed_by_call(blanked: str, ident_end: int) -> bool:
    j = ident_end
    n = len(blanked)
    while j < n and blanked[j] in " \t\r\n":
        j += 1
    return j < n and blanked[j] == "("


@dataclass
class UseClassification:
    kind: ReferenceKind
    notes: list[str] = field(default_factory=list)
    proven: bool = True


def _statement_span(blanked: str, start: int, *, language: str = "st") -> tuple[int, int]:
    statements = _split_statements(blanked, language=language)
    for span_start, span_end in statements:
        if span_start <= start < span_end:
            return span_start, span_end
    if statements:
        return statements[0][0], statements[-1][1]
    return 0, len(blanked)


def _classify_use(blanked: str, start: int, end: int, *, language: str) -> UseClassification:
    """Classify one identifier occurrence in blanked body text (body-relative)."""
    if language in ("python", "cpp"):
        return UseClassification(
            kind="unresolved",
            notes=["Dynamic host-language references are not resolved; occurrence is lexical only."],
            proven=False,
        )
    if language == "il":
        return _classify_il_use(blanked, start, end)

    stmt_start, stmt_end = _statement_span(blanked, start, language=language)
    stmt = blanked[stmt_start:stmt_end]
    ident_depth = _depth_at(blanked, start)

    assigns: list[tuple[int, int]] = []
    depth = 0
    i = 0
    while i < len(stmt):
        char = stmt[i]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            depth = max(0, depth - 1)
        elif depth >= 0 and stmt.startswith(":=", i):
            assigns.append((stmt_start + i, depth))
            i += 1
        i += 1

    governing = None
    next_same_depth = None
    for pos, dep in assigns:
        if dep != ident_depth:
            continue
        if pos < start:
            governing = pos
        elif pos > start and next_same_depth is None:
            next_same_depth = pos

    if governing is not None:
        if _followed_by_call(blanked, end):
            return UseClassification(kind="call")
        return UseClassification(kind="read")

    if next_same_depth is not None:
        if ident_depth > 0:
            return UseClassification(
                kind="unresolved",
                notes=[
                    "Named parameter association inside call arguments; "
                    "not treated as a project symbol write."
                ],
                proven=False,
            )
        return UseClassification(kind="write")

    if _followed_by_call(blanked, end):
        return UseClassification(kind="call")
    return UseClassification(kind="read")


_IL_WRITE_OPS = frozenset({"st", "stn", "s", "r", "stc", "stcn"})


def _classify_il_use(blanked: str, start: int, end: int) -> UseClassification:
    stmt_start, stmt_end = _statement_span(blanked, start, language="il")
    stmt = blanked[stmt_start:stmt_end]
    match = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)", stmt)
    if match is None:
        return UseClassification(kind="read")
    mnemonic = match.group(1)
    operand_start = stmt_start + match.end()
    if start < operand_start:
        if _followed_by_call(blanked, end):
            return UseClassification(kind="call")
        return UseClassification(kind="read")
    if mnemonic.casefold() in _IL_WRITE_OPS:
        return UseClassification(kind="write")
    if _followed_by_call(blanked, end):
        return UseClassification(kind="call")
    return UseClassification(kind="read")


def _local_variable_names(project_path: str, pou_name: str) -> set[str]:
    try:
        variables = list_variables(project_path, pou_name)
    except ToolError:
        return set()
    return {item["name"].casefold() for item in variables if item["class"] != "external"}


def _offset_to_line_col(text: str, offset: int) -> tuple[int, int]:
    line_starts = [0]
    for i, ch in enumerate(text):
        if ch == "\n":
            line_starts.append(i + 1)
    line = 1
    for i in range(len(line_starts) - 1, -1, -1):
        if line_starts[i] <= offset:
            line = i + 1
            break
    return line, offset - line_starts[line - 1] + 1


def _graph_site_for_node(
    *,
    pou_name: str,
    language: str,
    node: dict[str, Any],
    rung_id: str,
    target_name: str,
) -> ReferenceSite | None:
    node_id = node.get("id")
    kind = node.get("kind")
    label = node.get("label")
    instance_name = node.get("instance_name")
    block_type = node.get("block_type")
    variant = node.get("variant")
    node_id_str = node_id if isinstance(node_id, str) else None
    rung_id_str = rung_id or None

    def site(relation: ReferenceKind, resolution: ResolutionStatus, notes: list[str]) -> ReferenceSite:
        return {
            "pou_name": pou_name,
            "pou_language": language,
            "kind": relation,
            "line": None,
            "column": None,
            "node_id": node_id_str,
            "rung_id": rung_id_str,
            "scope": "graph",
            "resolution": resolution,
            "notes": notes,
        }

    # Connector/continuation labels are wire names, not engineering symbols.
    if kind in ("connector", "continuation"):
        return None

    if kind == "block":
        if instance_name and _casefold_equal(str(instance_name), target_name):
            return site(
                "instantiate",
                "resolved",
                ["Function-block instance name from native graph node."],
            )
        if block_type and _casefold_equal(str(block_type), target_name):
            return site(
                "call",
                "resolved",
                ["Function/function-block type from native graph node."],
            )
        return None

    if label is None:
        return None
    label_text = str(label)
    if "." in target_name:
        if not _casefold_equal(label_text, target_name):
            return None
    elif not (
        _casefold_equal(label_text, target_name)
        or label_text.casefold().endswith("." + target_name.casefold())
    ):
        return None
    # Prefer matching the qualified full label when target is simple and label is qualified:
    # still a reference to that member segment.

    if kind == "contact":
        return site("read", "resolved", ["LD contact reads the addressed variable."])
    if kind == "coil":
        return site("write", "resolved", ["LD coil writes the addressed variable."])
    if kind == "input-variable":
        return site("read", "resolved", ["FBD input-variable node reads the variable."])
    if kind == "output-variable":
        return site("write", "resolved", ["FBD output-variable node writes the variable."])
    if kind == "inout-variable":
        return site(
            "write",
            "resolved",
            ["FBD in-out variable node is a write sink in the native graph evidence."],
        )
    if kind == "variable":
        variant_text = str(variant) if variant is not None else ""
        if variant_text.casefold() in ("output", "output-variable", "inout", "inout-variable"):
            return site("write", "resolved", ["Variable node variant indicates a write sink."])
        return site("read", "resolved", ["Variable node treated as a read by default."])
    return site(
        "graph_node",
        "unresolved",
        [f'Graph node kind "{kind}" matched by label; engineering role is not proven.'],
    )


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
        rung_id_str = rung_id if isinstance(rung_id, str) else ""
        for node in rung.get("nodes", []):
            if not isinstance(node, dict):
                continue
            node_map: dict[str, Any] = dict(node)
            site = _graph_site_for_node(
                pou_name=pou_name,
                language=language,
                node=node_map,
                rung_id=rung_id_str,
                target_name=target_name,
            )
            if site is not None:
                sites.append(site)
    return sites


def _scan_occurrences(body_text: str, target_name: str) -> list[tuple[int, int]]:
    return [(token.start, token.end) for token in find_identifier_occurrences(body_text, target_name)]


def _scan_target_occurrences(
    body_text: str,
    target_case: str,
    target_canonical: str,
) -> list[tuple[int, int, str]]:
    """Find (start, end, matched_text) for the target identity.

    A qualified target matches only the full dotted form, plus standalone
    (unqualified) uses of the member name. A simple target matches simple
    identifiers and the last segment of any qualified chain.
    """
    blanks = blank_trivia(body_text)
    found: list[tuple[int, int, str]] = []
    seen: set[tuple[int, int]] = set()

    def add(start: int, end: int) -> None:
        if (start, end) in seen:
            return
        seen.add((start, end))
        found.append((start, end, body_text[start:end]))

    if "." in target_canonical:
        for start, end in _scan_occurrences(body_text, target_canonical):
            add(start, end)
        simple = target_canonical.split(".")[-1]
        for start, end in _scan_occurrences(body_text, simple):
            # Include only standalone uses (not a segment of another qualifier).
            if start > 0 and blanks[start - 1] == ".":
                continue
            add(start, end)
        # Also allow the user-typed form if it differs only by case.
        if target_case.casefold() != target_canonical.casefold():
            for start, end in _scan_occurrences(body_text, target_case):
                add(start, end)
    else:
        for start, end in _scan_occurrences(body_text, target_case):
            add(start, end)
    found.sort(key=lambda item: (item[0], item[1]))
    return found


def _refine_textual_site(
    *,
    pou_name: str,
    language: str,
    body_text: str,
    start: int,
    end: int,
    matched_text: str,
    target_name: str,
    index: SymbolIndex,
    target_resolution: ResolutionStatus,
    target_canonical: str,
    local_names: set[str],
    symbol_kind: str | None,
) -> ReferenceSite:
    blanks = blank_trivia(body_text)
    classification = _classify_use(blanks, start, end, language=language)
    line, column = _offset_to_line_col(body_text, start)

    notes = list(classification.notes)
    kind = classification.kind
    resolution: ResolutionStatus

    is_qualified = "." in matched_text
    simple = matched_text.split(".")[-1].casefold()
    shadowed = simple in local_names

    if language in ("python", "cpp"):
        resolution = "unsupported"
        kind = "unresolved"
    elif target_resolution == "ambiguous":
        resolution = "ambiguous"
        notes.append("Multiple project symbols share this name; pass symbol_kind to disambiguate.")
    elif target_resolution == "unresolved":
        resolution = "unresolved"
        notes.append("No project definition matched this symbol name.")
    elif not classification.proven:
        resolution = "unresolved"
    else:
        resolution = "resolved"
        is_pou = symbol_kind in ("pou", None) and any(
            _casefold_equal(target_canonical, name) for name in index.pous
        )
        is_type = symbol_kind in ("data_type", "elementary_type", None) and (
            any(_casefold_equal(target_canonical, name) for name in index.data_types)
            or any(_casefold_equal(target_canonical, name) for name in index.elementary)
        )
        is_global = symbol_kind in ("global_variable", None) and (
            any(_casefold_equal(target_canonical, name) for name in index.resource_globals)
            or target_canonical.casefold() in index.gvl_members
        )
        is_builtin = symbol_kind in ("builtin_function", "builtin_function_block", None) and any(
            _casefold_equal(target_canonical, name) for name in index.builtins
        )

        if is_pou and kind == "read":
            kind = "call"
        elif is_type and kind in ("read", "call"):
            kind = "type"
        elif is_global and kind == "call" and not is_pou:
            kind = "read"
        elif is_builtin and kind == "read":
            kind = "call"

        if shadowed and not is_qualified and is_global:
            resolution = "unresolved"
            notes.append(
                "POU declares a local variable with the same name; unqualified reference is shadowed."
            )
        elif (
            resolution == "resolved"
            and not is_qualified
            and target_canonical.casefold() in index.gvl_members
            and not any(_casefold_equal(target_canonical, name) for name in index.resource_globals)
        ):
            resolution = "unresolved"
            notes.append(
                f'GVL member "{target_canonical}" requires qualified access; '
                "unqualified occurrence is not proven."
            )

    if kind in ("read", "write") and is_qualified and resolution == "resolved":
        kind = "qualified_read" if kind == "read" else "qualified_write"

    return {
        "pou_name": pou_name,
        "pou_language": language,
        "kind": kind,
        "line": line,
        "column": column,
        "node_id": None,
        "rung_id": None,
        "scope": "body",
        "resolution": resolution,
        "notes": notes,
    }


def _occurrence_targets(body_text: str, names: set[str]) -> list[tuple[int, int, str]]:
    """Find (start, end, name) for each project name present in body_text.

    Longer/qualified names win over shorter simple names at the same offset.
    """
    found: list[tuple[int, int, str]] = []
    for name in names:
        for start, end in _scan_occurrences(body_text, name):
            found.append((start, end, name))
    # Deduplicate by (start, end): prefer the longest matching name.
    by_span: dict[tuple[int, int], tuple[int, int, str]] = {}
    for start, end, name in found:
        key = (start, end)
        prev = by_span.get(key)
        if prev is None or len(name) > len(prev[2]):
            by_span[key] = (start, end, name)
    return sorted(by_span.values(), key=lambda item: (item[0], item[1]))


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
    - ``incoming``: sites in project POUs that mention the symbol. When
      ``pou_name`` is set, sites inside that POU are omitted.
    - ``outgoing``: sites inside ``pou_name`` that mention the symbol
      (requires ``pou_name``).
    - ``both``: every site that mentions the symbol across the project once
      (requires ``pou_name`` for API symmetry).

    ``line``/``column`` are 1-based against ``read_pou().body_text``, not the
    full persisted file. Graphical sites use ``node_id``/``rung_id``.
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
        "line/column coordinates are 1-based against read_pou().body_text, not the full file.",
    ]

    _, _, _, project = load_project_document(project_path)
    index = _build_symbol_index(project_path, project)
    pous = list_pous(project_path)

    target_case = symbol_name.strip()
    target_resolution, candidates, target_canonical = _resolve_target(index, target_case, symbol_kind)
    if symbol_kind is not None and candidates and symbol_kind not in candidates:
        limitations.append(
            f'Symbol kind filter "{symbol_kind}" does not match resolved candidates {candidates}.'
        )

    references: list[ReferenceSite] = []
    skipped: list[str] = []
    local_names_cache: dict[str, set[str]] = {}

    def should_scan(pou: PouInfo) -> bool:
        if direction == "outgoing":
            return pou_name is not None and _casefold_equal(pou["name"], pou_name)
        if direction == "incoming" and pou_name is not None:
            return not _casefold_equal(pou["name"], pou_name)
        return True

    def locals_for(pou_name_key: str) -> set[str]:
        if pou_name_key not in local_names_cache:
            local_names_cache[pou_name_key] = _local_variable_names(project_path, pou_name_key)
        return local_names_cache[pou_name_key]

    # Names to try matching (canonical + user input + simple GVL member name).
    match_names = [target_case]
    if target_canonical.casefold() != target_case.casefold():
        match_names.append(target_canonical)
    if "." in target_canonical:
        simple_member = target_canonical.split(".")[-1]
        if simple_member.casefold() != target_case.casefold():
            match_names.append(simple_member)

    for pou in pous:
        if not should_scan(pou):
            continue
        try:
            content_pou = read_pou(project_path, pou["name"])
        except ToolError as exc:
            skipped.append(f"{pou['name']}: {exc}")
            continue

        language = content_pou["language"]
        content = content_pou["content"]
        local_names = locals_for(pou["name"])

        if language in ("ld", "fbd"):
            try:
                envelope = parse_pou_envelope(content, pou["type"], pou["name"], language)
            except ToolError as exc:
                skipped.append(f"{pou['name']}: {exc}")
                continue
            graph_sites: list[ReferenceSite] = []
            seen_graph: set[tuple[Any, ...]] = set()
            for name in match_names:
                for site in _graph_sites(
                    pou_name=pou["name"],
                    language=language,
                    graph=envelope["graph"],
                    target_name=name,
                ):
                    key = (site["node_id"], site["kind"], site["rung_id"])
                    if key in seen_graph:
                        continue
                    seen_graph.add(key)
                    notes = list(site["notes"])
                    if target_resolution == "ambiguous":
                        site["resolution"] = "ambiguous"
                        notes.append(
                            "Multiple project symbols share this name; pass symbol_kind to disambiguate."
                        )
                    elif target_resolution == "unresolved":
                        site["resolution"] = "unresolved"
                        notes.append("No project definition matched this symbol name.")
                    site["notes"] = notes
                    graph_sites.append(site)
            references.extend(graph_sites)
            continue

        try:
            body_text = _body_text_for_language(content, language, pou["type"], pou["name"])
        except ToolError as exc:
            skipped.append(f"{pou['name']}: {exc}")
            continue

        for start, end, matched_text in _scan_target_occurrences(body_text, target_case, target_canonical):
            site = _refine_textual_site(
                pou_name=pou["name"],
                language=language,
                body_text=body_text,
                start=start,
                end=end,
                matched_text=matched_text,
                target_name=target_case,
                index=index,
                target_resolution=target_resolution,
                target_canonical=target_canonical,
                local_names=local_names,
                symbol_kind=symbol_kind,
            )
            references.append(site)

    if skipped:
        unique_skipped = sorted(set(skipped))
        limitations.append("Some POUs could not be inspected: " + "; ".join(unique_skipped[:10]))
        if len(unique_skipped) > 10:
            limitations.append(f"...and {len(unique_skipped) - 10} additional unreadable POUs.")

    deduped: list[ReferenceSite] = []
    seen: set[tuple[Any, ...]] = set()
    for site in references:
        key = (
            site["pou_name"].casefold(),
            site["kind"],
            site["line"],
            site["column"],
            site["node_id"],
            site["rung_id"],
            site["resolution"],
            tuple(site["notes"]),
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

    target_kind_out = symbol_kind or (candidates[0] if len(candidates) == 1 else "unknown")
    display_name = target_canonical if target_resolution == "resolved" else target_case

    return {
        "target": {
            "name": display_name,
            "kind": target_kind_out,
            "resolution": target_resolution,
            "candidates": ",".join(sorted(set(candidates))) if candidates else "",
        },
        "direction": direction,  # type: ignore[typeddict-item]
        "references": deduped,
        "completeness": "partial",
        "limitations": limitations,
    }


_PROVEN_DEP_KINDS = frozenset(
    {
        "call",
        "instantiate",
        "type",
        "task_program",
        "read",
        "write",
        "qualified_read",
        "qualified_write",
    }
)
_POU_DEP_KINDS = frozenset({"call", "instantiate", "type", "task_program"})


def _dependency_edges_for_names(
    *,
    project_path: str,
    source: PouInfo,
    names: set[str],
    index: SymbolIndex,
) -> list[DependencyEdge]:
    """Outgoing edges from source POU to the given project names."""
    try:
        content_pou = read_pou(project_path, source["name"])
    except ToolError:
        return []
    language = content_pou["language"]
    content = content_pou["content"]
    local_names = _local_variable_names(project_path, source["name"])
    edges: list[DependencyEdge] = []

    if language in ("python", "cpp"):
        # Never promote host-language lexical occurrences to proven dependencies.
        return []

    if language in ("ld", "fbd"):
        try:
            envelope = parse_pou_envelope(content, source["type"], source["name"], language)
        except ToolError:
            return []
        for name in names:
            for site in _graph_sites(
                pou_name=source["name"],
                language=language,
                graph=envelope["graph"],
                target_name=name,
            ):
                if site["resolution"] != "resolved" or site["kind"] not in _PROVEN_DEP_KINDS:
                    continue
                edges.append({"source": source["name"], "target": name, "kind": site["kind"], "site": site})
        return edges

    try:
        body_text = _body_text_for_language(content, language, source["type"], source["name"])
    except ToolError:
        return []

    for start, end, name in _occurrence_targets(body_text, names):
        target_resolution, _c, target_canonical = _resolve_target(index, name, None)
        site = _refine_textual_site(
            pou_name=source["name"],
            language=language,
            body_text=body_text,
            start=start,
            end=end,
            matched_text=body_text[start:end],
            target_name=name,
            index=index,
            target_resolution=target_resolution,
            target_canonical=target_canonical,
            local_names=local_names,
            symbol_kind=None,
        )
        if site["resolution"] != "resolved" or site["kind"] not in _PROVEN_DEP_KINDS:
            continue
        edges.append({"source": source["name"], "target": name, "kind": site["kind"], "site": site})

    # Declared variable types that never appear as body tokens.
    try:
        declared = list_variables(project_path, source["name"])
    except ToolError:
        declared = []
    for variable in declared:
        declared_type = variable["type"]
        for name in names:
            if not (
                _casefold_equal(name, declared_type)
                or re.search(rf"\b{re.escape(name)}\b", declared_type, re.IGNORECASE)
            ):
                continue
            if not (
                any(_casefold_equal(name, dt) for dt in index.data_types)
                or any(_casefold_equal(name, et) for et in index.elementary)
                or any(_casefold_equal(name, p) for p in index.pous)
            ):
                continue
            if any(_casefold_equal(edge["target"], name) and edge["kind"] == "type" for edge in edges):
                continue
            site = ReferenceSite(
                pou_name=source["name"],
                pou_language=language,
                kind="type",
                line=None,
                column=None,
                node_id=None,
                rung_id=None,
                scope="declaration",
                resolution="resolved",
                notes=[f'Declared variable type references "{name}".'],
            )
            edges.append({"source": source["name"], "target": name, "kind": "type", "site": site})
    return edges


def get_dependencies(project_path: str, pou_name: str) -> GetDependenciesResult:
    """Return outgoing and incoming project-level dependencies for one POU.

    Dependencies are proven project-symbol relationships only. Python and C++
    lexical occurrences are never treated as proven outgoing or reverse
    dependencies. Reverse edges use the same resolution rules as outgoing edges.
    """
    if not pou_name.strip():
        raise ToolError("pou_name must not be empty")

    from openplc_engineering_mcp.openplc.execution import get_execution_configuration

    pous = list_pous(project_path)
    source = next((item for item in pous if _casefold_equal(item["name"], pou_name)), None)
    if source is None:
        raise ToolError(f'POU not found: "{pou_name}"')

    limitations: list[str] = [
        "Dependencies are limited to project-resolvable symbols; library internals are not expanded.",
        "Python/C++ dynamic references are not treated as proven dependencies.",
        "line/column coordinates are 1-based against the site POU body_text.",
    ]

    _, _, _, project = load_project_document(project_path)
    index = _build_symbol_index(project_path, project)

    # Candidate dependency names present in the source POU.
    candidate_names: set[str] = set()
    candidate_names.update(index.pous - {source["name"]})
    candidate_names.update(index.data_types)
    candidate_names.update(index.resource_globals)
    candidate_names.update(index.gvl_names)
    candidate_names.update(index.gvl_members.values())
    candidate_names.update(index.builtins)
    candidate_names.update(index.elementary)

    present_names: set[str] = set()
    source_language = source["language"]
    try:
        source_content = read_pou(project_path, source["name"])
    except ToolError as exc:
        raise ToolError(f'Could not read POU "{pou_name}": {exc}') from exc

    if source_language in ("ld", "fbd"):
        try:
            envelope = parse_pou_envelope(
                source_content["content"], source["type"], source["name"], source_language
            )
            graph = envelope["graph"] or {}
            labels: set[str] = set()
            for rung in graph.get("rungs", []):
                for node in rung.get("nodes", []):
                    for key in ("label", "instance_name", "block_type"):
                        value = node.get(key)
                        if isinstance(value, str):
                            labels.add(value)
                            labels.add(value.split(".")[-1])
            for name in candidate_names:
                if any(_casefold_equal(name, label) for label in labels):
                    present_names.add(name)
        except ToolError as exc:
            limitations.append(f'Graphical body of "{pou_name}" could not be parsed: {exc}')
    elif source_language in ("python", "cpp"):
        limitations.append(
            f'"{pou_name}" is {source_language}; lexical host-language occurrences '
            "are not proven dependencies."
        )
    else:
        try:
            body_text = _body_text_for_language(
                source_content["content"],
                source_language,
                source["type"],
                source["name"],
            )
        except ToolError as exc:
            limitations.append(f'Body of "{pou_name}" could not be parsed: {exc}')
            body_text = ""
        body_tokens = {name for name in candidate_names if _scan_occurrences(body_text, name)}
        try:
            declared = list_variables(project_path, source["name"])
        except ToolError:
            declared = []
        type_names: set[str] = set()
        for variable in declared:
            declared_type = variable["type"]
            for name in candidate_names:
                if _casefold_equal(name, declared_type) or re.search(
                    rf"\b{re.escape(name)}\b", declared_type, re.IGNORECASE
                ):
                    type_names.add(name)
        present_names = body_tokens | type_names

    dependencies = _dependency_edges_for_names(
        project_path=project_path,
        source=source,
        names=present_names,
        index=index,
    )

    # Task/program instance bindings (structural; independent of body language).
    try:
        execution = get_execution_configuration(project_path)
        for instance in execution["program_instances"]:
            if _casefold_equal(instance["program"], source["name"]):
                site = ReferenceSite(
                    pou_name=source["name"],
                    pou_language=source_language,
                    kind="task_program",
                    line=None,
                    column=None,
                    node_id=None,
                    rung_id=None,
                    scope="execution",
                    resolution="resolved",
                    notes=[],
                )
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

    # Reverse: other POUs with proven call/instantiate/type sites mentioning this POU.
    reverse: list[DependencyEdge] = []
    skipped: list[str] = []
    for other in pous:
        if _casefold_equal(other["name"], source["name"]):
            continue
        try:
            other_content = read_pou(project_path, other["name"])
        except ToolError as exc:
            skipped.append(f"{other['name']}: {exc}")
            continue
        other_language = other_content["language"]
        if other_language in ("python", "cpp"):
            continue
        other_local = _local_variable_names(project_path, other["name"])

        if other_language in ("ld", "fbd"):
            try:
                envelope = parse_pou_envelope(
                    other_content["content"],
                    other["type"],
                    other["name"],
                    other_language,
                )
            except ToolError as exc:
                skipped.append(f"{other['name']}: {exc}")
                continue
            sites = _graph_sites(
                pou_name=other["name"],
                language=other_language,
                graph=envelope["graph"],
                target_name=source["name"],
            )
        else:
            try:
                other_body = _body_text_for_language(
                    other_content["content"],
                    other_language,
                    other["type"],
                    other["name"],
                )
            except ToolError as exc:
                skipped.append(f"{other['name']}: {exc}")
                continue
            sites = []
            target_resolution, _c, target_canonical = _resolve_target(index, source["name"], "pou")
            for start, end in _scan_occurrences(other_body, source["name"]):
                sites.append(
                    _refine_textual_site(
                        pou_name=other["name"],
                        language=other_language,
                        body_text=other_body,
                        start=start,
                        end=end,
                        matched_text=other_body[start:end],
                        target_name=source["name"],
                        index=index,
                        target_resolution=target_resolution,
                        target_canonical=target_canonical,
                        local_names=other_local,
                        symbol_kind="pou",
                    )
                )

        for site in sites:
            if site["resolution"] != "resolved":
                continue
            # Only call/instantiate/type prove a dependency on a POU.
            if site["kind"] not in _POU_DEP_KINDS:
                continue
            reverse.append(
                {
                    "source": other["name"],
                    "target": source["name"],
                    "kind": site["kind"],
                    "site": site,
                }
            )

    if skipped:
        unique_skipped = sorted(set(skipped))
        limitations.append("Some POUs could not be inspected: " + "; ".join(unique_skipped[:10]))

    def dedupe(edges: list[DependencyEdge]) -> list[DependencyEdge]:
        seen: set[tuple[Any, ...]] = set()
        out: list[DependencyEdge] = []
        for edge in edges:
            site = edge["site"]
            key = (
                edge["source"].casefold(),
                edge["target"].casefold(),
                edge["kind"],
                site["line"],
                site["column"],
                site["node_id"],
                site["scope"],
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

    return {
        "root": {
            "name": source["name"],
            "type": source["type"],
            "language": source["language"],
        },
        "dependencies": dedupe(dependencies),
        "reverse_dependencies": dedupe(reverse),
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

    This is a symbol-name search, not a free-text source grep.
    """
    if not query:
        raise ToolError("query must not be empty")

    from openplc_engineering_mcp.openplc.symbols import list_symbols

    discovered = list_symbols(project_path, kinds=kinds)
    needle = query if case_sensitive else query.casefold()
    matches: list[SearchMatch] = []
    for symbol in discovered["symbols"]:
        name = symbol["name"] if case_sensitive else symbol["name"].casefold()
        qualified = symbol["qualified_name"] if case_sensitive else symbol["qualified_name"].casefold()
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
