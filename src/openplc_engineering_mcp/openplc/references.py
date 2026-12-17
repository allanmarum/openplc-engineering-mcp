"""Conservative project-wide reference, dependency, and symbol search."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.datatypes import list_datatypes
from openplc_engineering_mcp.openplc.graphical import DomainGraph, parse_pou_envelope
from openplc_engineering_mcp.openplc.lexical import (
    blank_trivia,
    find_identifier_occurrences,
    tokenize_qualified_names,
)
from openplc_engineering_mcp.openplc.native_catalog import builtin_catalog
from openplc_engineering_mcp.openplc.native_configuration import inspect_gvls
from openplc_engineering_mcp.openplc.native_project import (
    NativeCallEvidence,
    NativeScopedSite,
    inspect_native_call_sites,
)
from openplc_engineering_mcp.openplc.pous import PouInfo, _find_pou_matches, list_pous, read_pou
from openplc_engineering_mcp.openplc.project import load_project_document, resolve_project_root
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
    native_evidence: NotRequired[dict[str, Any]]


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
    function_blocks: set[str] = field(default_factory=set)
    data_types: set[str] = field(default_factory=set)
    structure_members: dict[str, list[str]] = field(default_factory=dict)
    duplicate_data_types: set[str] = field(default_factory=set)
    resource_globals: set[str] = field(default_factory=set)
    gvl_names: set[str] = field(default_factory=set)
    gvl_members: dict[str, str] = field(default_factory=dict)
    gvl_members_by_simple: dict[str, list[str]] = field(default_factory=dict)
    builtins: set[str] = field(default_factory=set)
    builtin_functions: set[str] = field(default_factory=set)
    builtin_function_blocks: set[str] = field(default_factory=set)
    elementary: set[str] = field(default_factory=set)


def _build_symbol_index(project_path: str, project: dict[str, Any]) -> SymbolIndex:
    index = SymbolIndex()
    for pou in list_pous(project_path):
        index.pous.add(pou["name"])
        if pou["type"] == "function-block":
            index.function_blocks.add(pou["name"])
    seen_types: set[str] = set()
    for item in list_datatypes(project_path):
        name = item["name"]
        if name.casefold() in seen_types:
            index.duplicate_data_types.add(name.casefold())
        seen_types.add(name.casefold())
        index.data_types.add(name)
        if item["kind"] == "structure":
            for member in item["fields"]:
                qualified = f'{name}.{member["name"]}'
                index.structure_members.setdefault(qualified.casefold(), []).append(qualified)
    for item in list_global_variables(project_path):
        index.resource_globals.add(item["name"])
    catalog = builtin_catalog()
    index.builtin_functions.update(catalog["functions"])
    index.builtin_function_blocks.update(catalog["function_blocks"])
    index.builtins.update(index.builtin_functions | index.builtin_function_blocks)
    index.elementary.update(catalog["elementary_types"])

    # Reuse the same native GVL schema/projection as symbol discovery.
    for entry in inspect_gvls(project):
        gvl_name = entry["name"]
        index.gvl_names.add(gvl_name)
        for item in entry["variables"]:
            member = item["name"]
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
    add_if(any(folded == item.casefold() for item in index.builtin_functions), "builtin_function")
    add_if(
        any(folded == item.casefold() for item in index.builtin_function_blocks),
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
        if len(members) > 1 or (members and resource_hit):
            return "ambiguous", candidates, target
        if len(members) == 1 and (
            symbol_kind == "global_variable" or candidates == ["global_variable"]
        ):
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


def _assignment_suffix(suffix: str) -> bool:
    """Only designator suffixes, not conditions or other operands, precede an assignment."""
    i = 0
    while i < len(suffix):
        if suffix[i].isspace():
            i += 1
        elif suffix[i] == "[":
            depth = 1
            i += 1
            while i < len(suffix) and depth:
                if suffix[i] == "[":
                    depth += 1
                elif suffix[i] == "]":
                    depth -= 1
                i += 1
            if depth:
                return False
        elif suffix[i] == ".":
            member = re.match(r"\.\s*[A-Za-z_][A-Za-z0-9_]*", suffix[i:])
            if member is None:
                return False
            i += member.end()
        else:
            return False
    return True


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

    next_same_depth = next(
        (pos for pos, dep in assigns if dep == ident_depth and pos >= end), None
    )
    # IF/WHILE/CASE conditions and FOR bounds may share a semicolon-delimited
    # statement with an assignment. A token is a write only when it is part
    # of the designator immediately preceding the assignment operator.
    if next_same_depth is not None and _assignment_suffix(blanked[end:next_same_depth]):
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
    variables = list_variables(project_path, pou_name)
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
        if block_type and _casefold_equal(str(block_type), target_name):
            return site(
                "call",
                "resolved",
                ["Function/function-block type from native graph node."],
            )
        if instance_name and _casefold_equal(str(instance_name), target_name):
            return site(
                "instantiate",
                "resolved",
                ["Function-block instance name from native graph node."],
            )
        return None

    if label is None:
        return None
    label_text = str(label)
    if not _casefold_equal(label_text, target_name):
        return None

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


def _binding_issue(
    index: SymbolIndex,
    target_canonical: str,
    matched_name: str,
    kind: ReferenceKind,
    local_names: set[str],
    symbol_kind: str | None,
    *,
    explicit_block_type: bool = False,
) -> str | None:
    """Check that the occurrence's identity and role support a proven project binding."""
    if not _casefold_equal(matched_name, target_canonical):
        return f'GVL member "{target_canonical}" requires qualified access; occurrence is not proven.'

    root = matched_name.split(".", 1)[0].casefold()
    if root in local_names and not explicit_block_type:
        return "POU declares a local variable with the same name; reference may be shadowed."

    candidates = _candidates_for(index, target_canonical)
    category = symbol_kind or (candidates[0] if len(candidates) == 1 else None)
    if category in ("pou", "builtin_function", "builtin_function_block"):
        if kind != "call":
            return "Identifier occurrence does not establish a function or function-block call."
    elif category == "global_variable":
        if kind not in ("read", "write", "qualified_read", "qualified_write"):
            return "Occurrence does not establish a global variable access."
    else:
        return "Occurrence does not establish a binding of this symbol kind."
    return None


def _graph_sites(
    *,
    pou_name: str,
    language: str,
    graph: DomainGraph | dict[str, Any] | None,
    target_name: str,
    index: SymbolIndex,
    local_names: set[str],
    symbol_kind: str | None = None,
) -> list[ReferenceSite]:
    if graph is None:
        return []
    resolution, _, canonical = _resolve_target(index, target_name, symbol_kind)
    match_names = [canonical]
    if canonical.casefold() in index.gvl_members:
        match_names.append(canonical.rsplit(".", 1)[-1])
    elif resolution == "ambiguous" and "." not in target_name:
        match_names.extend(index.gvl_members_by_simple.get(target_name.casefold(), []))

    sites: list[ReferenceSite] = []
    for rung in graph.get("rungs", []):
        rung_id = rung.get("id")
        rung_id_str = rung_id if isinstance(rung_id, str) else ""
        for node in rung.get("nodes", []):
            if not isinstance(node, dict):
                continue
            node_map: dict[str, Any] = dict(node)
            for name in match_names:
                site = _graph_site_for_node(
                    pou_name=pou_name,
                    language=language,
                    node=node_map,
                    rung_id=rung_id_str,
                    target_name=name,
                )
                if site is None:
                    continue
                if resolution != "resolved":
                    site["resolution"] = resolution
                    site["notes"].append("Project symbol identity is ambiguous or unresolved.")
                elif site["resolution"] == "resolved":
                    issue = _binding_issue(
                        index,
                        canonical,
                        name,
                        site["kind"],
                        local_names,
                        symbol_kind,
                        explicit_block_type=(
                            node_map.get("kind") == "block" and site["kind"] == "call"
                        ),
                    )
                    if issue is not None:
                        site["resolution"] = "unresolved"
                        site["notes"].append(issue)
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
    # A simple-name scanner can return the terminal segment of an unrelated
    # qualified chain. Such a segment is not a proven project-level binding.
    is_member_segment = (
        not is_qualified
        and (blanks[:start].rstrip().endswith(".") or blanks[end:].lstrip().startswith("."))
    )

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
    elif is_member_segment:
        resolution = "unresolved"
        notes.append("A member-name segment alone does not establish the qualified symbol identity.")
    else:
        issue = _binding_issue(
            index, target_canonical, matched_text, kind, local_names, symbol_kind
        )
        resolution = "unresolved" if issue is not None else "resolved"
        if issue is not None:
            notes.append(issue)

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


def _qualify_body_site(
    site: ReferenceSite, path: str, content: str, target: str, index: SymbolIndex,
    evidence: NativeCallEvidence,
) -> None:
    """A lexical/graph role and unique-looking name alone are only a candidate."""
    if site["resolution"] != "resolved":
        return
    line, column = site["line"], site["column"]
    if (
        site["pou_language"] == "st" and site["kind"] == "call"
        and line is not None and column is not None
        and _candidates_for(index, target) == ["pou"]
        and (path, line, column, target.casefold()) in evidence.sites
        and evidence.snapshot is not None
        and evidence.snapshot.files.get(path) == content.encode("utf-8")
    ):
        site["notes"].append("Confirmed: native STruC++ function symbol, scope and persisted call location.")
        return
    site["resolution"] = "unresolved"
    site["notes"].append("Candidate: lexical or graph role; unique semantic binding is not qualified.")


def _native_scoped_sites(
    evidence: NativeCallEvidence, path: str, content: str
) -> list[NativeScopedSite]:
    if evidence.snapshot is None or evidence.snapshot.files.get(path) != content.encode("utf-8"):
        return []
    return [site for site in evidence.scoped if site.path == path]


def _native_type_sites(
    evidence: NativeCallEvidence, pou: PouInfo, content: str, target: str, index: SymbolIndex
) -> list[ReferenceSite]:
    if (
        _candidates_for(index, target) != ["data_type"] or evidence.snapshot is None
        or evidence.snapshot.files.get(pou["path"]) != content.encode("utf-8")
    ):
        return []
    matches = [
        item for item in evidence.types
        if item.path == pou["path"] and _casefold_equal(item.target, target)
    ]
    if len(matches) != 1:
        return []
    return [{
        "pou_name": pou["name"], "pou_language": pou["language"], "kind": "type",
        "line": None, "column": None, "node_id": None, "rung_id": None,
        "scope": "declaration", "resolution": "resolved",
        "notes": [f'Confirmed: native STruC++ datatype declaration identity "{matches[0].target}".'],
    }]


def _native_library_sites(
    evidence: NativeCallEvidence, pou: PouInfo, content: str, target: str
) -> list[ReferenceSite]:
    matches = [
        identity for identity in evidence.libraries
        if _casefold_equal(identity.qualified_name, target)
    ]
    if len(matches) != 1:
        return []
    identity = matches[0]
    return [
        {
            "pou_name": pou["name"], "pou_language": pou["language"], "kind": "call",
            "line": binding.line, "column": binding.column, "node_id": None, "rung_id": None,
            "scope": "body", "resolution": "resolved",
            "notes": [
                f'Confirmed: native selected library callable "{identity.qualified_name}" '
                f'(archive version {identity.version}).',
                "Coordinates identify the persisted call or instance token; no library code was executed.",
            ],
        }
        for binding in _native_scoped_sites(evidence, pou["path"], content)
        if binding.kind in ("library_function", "library_fb_instance", "library_method")
        and binding.target is not None and _casefold_equal(binding.target, target)
    ]


def _native_member_sites(
    evidence: NativeCallEvidence, pou: PouInfo, content: str, target: str,
    target_kind: str, target_path: str | None,
) -> list[ReferenceSite]:
    if evidence.snapshot is None or evidence.snapshot.files.get(pou["path"]) != content.encode("utf-8"):
        return []
    sites: list[ReferenceSite] = []
    for binding in evidence.members:
        if (
            binding.path != pou["path"] or binding.target_kind != target_kind
            or not _casefold_equal(binding.target, target)
            or (target_path is not None and binding.target_path != target_path)
        ):
            continue
        roles: list[ReferenceKind] = (
            ["qualified_read", "qualified_write"] if binding.role == "inout"
            else ["qualified_read"] if binding.role == "read" else ["qualified_write"]
        )
        anchor = {
            "named_argument": "Coordinates identify the named formal label.",
            "positional_call": "Coordinates identify the callee/instance token for positional association.",
            "member_root": "Coordinates identify the access-path root, not an individual member token.",
        }[binding.anchor]
        notes = [f'Confirmed: native declaration identity "{binding.target}".', anchor]
        if binding.anchor != "member_root":
            notes.append("Formal direction describes potential argument transfer, not runtime execution.")
        if binding.role == "inout":
            notes.append("Native VAR_IN_OUT association permits both reading and writing.")
        for role in roles:
            sites.append({
                "pou_name": pou["name"], "pou_language": pou["language"], "kind": role,
                "line": binding.line, "column": binding.column, "node_id": None, "rung_id": None,
                "scope": "body", "resolution": "resolved", "notes": notes,
            })
    return sites


def _native_graph_sites(
    evidence: NativeCallEvidence, pou: PouInfo, content: str, target: str,
    kind: str, index: SymbolIndex, target_path: str | None = None,
) -> list[ReferenceSite]:
    """Resolve graph calls, instances and formal/actual pin roles from one snapshot."""
    if evidence.snapshot is None or evidence.snapshot.files.get(pou["path"]) != content.encode("utf-8"):
        return []
    sites: list[ReferenceSite] = []

    def add(node: str, rung: str, role: ReferenceKind, notes: list[str]) -> None:
        site: ReferenceSite = {
            "pou_name": pou["name"], "pou_language": pou["language"], "kind": role,
            "line": None, "column": None, "node_id": node, "rung_id": rung,
            "scope": "graph", "resolution": "resolved", "notes": notes,
        }
        if site not in sites:
            sites.append(site)

    local = kind == "local_variable" and target_path == pou["path"]
    global_target = (
        kind == "global_variable"
        and _resolve_target(index, target, None)[0] == "resolved"
        and _candidates_for(index, target) == ["global_variable"]
    )
    local_name = target.rsplit(".", 1)[-1]

    def access_role(write: bool) -> ReferenceKind:
        if global_target and "." in target:
            return "qualified_write" if write else "qualified_read"
        return "write" if write else "read"

    if local or global_target:
        for binding in evidence.graph:
            if binding.path != pou["path"]:
                continue
            if (local and not binding.is_global and _casefold_equal(binding.name, local_name)) or (
                global_target and binding.is_global and _casefold_equal(binding.name, target)
            ):
                notes = (
                    "Confirmed: native VAR_EXTERNAL binding to a unique configuration global or GVL member."
                    if global_target else
                    "Confirmed: native scoped declaration and Editor variable reference."
                )
                add(binding.node_id, binding.rung_id, access_role(binding.role == "write"), [
                    notes, "Graph node denotes potential access, not runtime execution.",
                ])
    for block in evidence.graph_blocks:
        if block.path != pou["path"]:
            continue
        if kind == block.target_kind and _casefold_equal(block.target, target) and (
            kind == "library_function_block" or _candidates_for(index, target) == [kind]
        ):
            add(block.node_id, block.rung_id, "call", [
                f'Confirmed: native graphical block declaration "{block.target}".',
                "The block node is a potential call site, not proof of execution.",
            ])
        if local and block.instance is not None and _casefold_equal(block.instance, local_name):
            add(block.node_id, block.rung_id, "instantiate", [
                f'Confirmed: native scoped FB instance of "{block.target}".',
                "The node identifies the declared instance, not runtime state.",
            ])
        for pin in block.pins:
            association = f'Native {pin.anchor} association for "{block.target}.{pin.name}".'
            if pin.anchor == "connected" and pin.actual is not None and (
                (local and not pin.actual_global and _casefold_equal(pin.actual, local_name))
                or (global_target and pin.actual_global and _casefold_equal(pin.actual, target))
            ):
                notes = (
                    "Confirmed: native VAR_EXTERNAL binding at a connected graphical pin."
                    if global_target else "Confirmed: native scoped connected-variable identity."
                )
                add(block.node_id, block.rung_id, access_role(pin.direction == "output"), [
                    notes, association,
                ])
            if (
                kind == "local_variable" and block.target_kind == "pou" and not pin.result
                and target_path == block.target_path
                and _casefold_equal(target, f"{block.target}.{pin.name}")
            ):
                add(block.node_id, block.rung_id,
                    "qualified_write" if pin.direction == "input" else "qualified_read", [
                        "Confirmed: native formal declaration and graphical pin identity.", association,
                        "The formal role describes potential transfer, not runtime execution.",
                    ])
    return sites


def _native_global_sites(
    evidence: NativeCallEvidence, pou: PouInfo, content: str, target: str, index: SymbolIndex
) -> list[ReferenceSite]:
    if _resolve_target(index, target, None)[0] != "resolved" or _candidates_for(index, target) != [
        "global_variable"
    ]:
        return []
    sites: list[ReferenceSite] = []
    for binding in _native_scoped_sites(evidence, pou["path"], content):
        if not binding.kind.startswith("global_") or not _casefold_equal(binding.name, target):
            continue
        read: ReferenceKind = "qualified_read" if "." in target else "read"
        write: ReferenceKind = "qualified_write" if "." in target else "write"
        roles: list[ReferenceKind] = [read] if binding.kind == "global_read" else (
            [write] if binding.kind == "global_write" else [read, write]
        )
        notes = ["Confirmed: native VAR_EXTERNAL binding to a unique configuration global or GVL member."]
        if binding.kind == "global_inout":
            notes.append("Native VAR_IN_OUT binding permits both reading and writing this actual.")
        for role in roles:
            sites.append({
                "pou_name": pou["name"], "pou_language": pou["language"], "kind": role,
                "line": binding.line, "column": binding.column, "node_id": None, "rung_id": None,
                "scope": "body", "resolution": "resolved", "notes": notes,
            })
    return sites


def _native_fb_sites(
    evidence: NativeCallEvidence, pou: PouInfo, content: str, target: str, index: SymbolIndex
) -> list[ReferenceSite]:
    if _candidates_for(index, target) != ["pou"]:
        return []
    return [
        {
            "pou_name": pou["name"],
            "pou_language": pou["language"],
            "kind": "call",
            "line": binding.line,
            "column": binding.column,
            "node_id": None,
            "rung_id": None,
            "scope": "body",
            "resolution": "resolved",
            "notes": [
                f'Confirmed: native STruC++ FB instance "{binding.name}" of type "{binding.target}".',
                "The coordinates identify the instance token, not the FB type name.",
            ],
        }
        for binding in _native_scoped_sites(evidence, pou["path"], content)
        if binding.kind == "fb_instance" and binding.target is not None
        and _casefold_equal(binding.target, target)
    ]


def _local_target(
    project_path: str, name: str, limitations: list[str]
) -> tuple[PouInfo, str, ResolutionStatus] | None:
    """Resolve an explicit POU.Variable identity from the native declaration reader."""
    owner_name, separator, variable_name = name.partition(".")
    if not separator or not variable_name or "." in variable_name:
        return None
    owners = _find_pou_matches(resolve_project_root(project_path), owner_name)
    if not owners:
        return None
    if len(owners) != 1:
        limitations.append("Scoped variable owner is ambiguous.")
        return owners[0], variable_name, "ambiguous"
    owner = owners[0]
    try:
        variables = list_variables(project_path, owner["name"])
    except ToolError as exc:
        limitations.append(f'Could not inspect scoped declarations in "{owner["name"]}": {exc}')
        return None
    matches = [
        item for item in variables if _casefold_equal(item["name"], variable_name)
        and item["class"] not in ("external", "global")
    ]
    if not matches:
        return None
    return owner, matches[0]["name"], "resolved" if len(matches) == 1 else "ambiguous"


def _qualify_local_site(
    site: ReferenceSite, bindings: list[NativeScopedSite], variable_name: str,
    resolution: ResolutionStatus, index: SymbolIndex,
) -> None:
    if site["pou_language"] in ("python", "cpp"):
        site["resolution"] = "unsupported"
        return
    site["resolution"] = "ambiguous" if resolution == "ambiguous" else "unresolved"
    matching = [
        binding for binding in bindings
        if (binding.line, binding.column) == (site["line"], site["column"])
        and _casefold_equal(binding.name, variable_name)
    ]
    if resolution == "resolved" and len(matching) == 1:
        for binding in matching:
            if binding.kind == "fb_instance" and (
                binding.target is None or _candidates_for(index, binding.target) != ["pou"]
            ):
                site["notes"] = ["Native local declaration identified; FB type identity is not unique."]
                return
            if binding.kind == "local_reference":
                site["kind"] = "unresolved"
                site["notes"] = ["Native local declaration binding confirmed; access role is incomplete."]
                return
            roles: dict[str, ReferenceKind] = {
                "fb_instance": "call", "library_fb_instance": "call", "library_method": "call",
                "local_read": "read", "local_write": "write", "local_inout": "write",
                "local_part_read": "read", "local_part_write": "write", "local_part_inout": "write",
            }
            site["kind"] = roles[binding.kind]
            site["resolution"] = "resolved"
            site["notes"] = ["Confirmed: native STruC++ local declaration and access role."]
            if binding.kind == "fb_instance":
                site["notes"].append(f'Native project FB type: "{binding.target}".')
            if binding.kind == "library_fb_instance":
                site["notes"].append(f'Native selected library FB type: "{binding.target}".')
            if binding.kind == "library_method":
                site["notes"].append(f'Native selected library method: "{binding.target}".')
            if binding.kind.startswith("local_part_"):
                site["notes"].append("Access to a native-validated element/member, not the entire aggregate.")
            if binding.kind in ("local_inout", "local_part_inout"):
                site["notes"].append(
                    "Native VAR_IN_OUT binding permits both reading and writing this actual."
                )
            return
    site["notes"].append(
        "Candidate: scoped variable occurrence without qualified native binding and access role."
    )


def find_references(
    project_path: str,
    symbol_name: str,
    *,
    symbol_kind: str | None = None,
    direction: str = "incoming",
    pou_name: str | None = None,
    native_evidence: bool = False,
    _include_instance_calls: bool = True,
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
        "Scoped ST calls and variable references and supported direct LD/FBD variable nodes use "
        "native semantic evidence; other sites are candidates.",
        "Python and C++ dynamic references are classified unsupported/unresolved.",
        "Explicit library::callable identities require a verified selected .stlib and native binding; "
        "unqualified library names retain existing project-symbol search behavior.",
        "line/column coordinates are 1-based against read_pou().body_text, not the full file.",
    ]

    call_evidence = inspect_native_call_sites(project_path)
    limitations.append("Native scoped analysis: " + call_evidence.status)
    _, _, _, project = load_project_document(project_path)
    index = _build_symbol_index(project_path, project)
    pous = list_pous(project_path)

    target_case = symbol_name.strip()
    target_resolution, candidates, target_canonical = _resolve_target(index, target_case, symbol_kind)
    library_targets = [
        item for item in call_evidence.libraries
        if _casefold_equal(item.qualified_name, target_case)
        and symbol_kind in (None, item.kind)
    ]
    if len(library_targets) == 1:
        target_resolution, candidates = "resolved", [library_targets[0].kind]
        target_canonical = library_targets[0].qualified_name
    local_target = (
        _local_target(project_path, target_case, limitations)
        if symbol_kind in (None, "local_variable") else None
    )
    structure_matches = (
        index.structure_members.get(target_case.casefold(), [])
        if symbol_kind in (None, "data_type_member") else []
    )
    structure_query = bool(structure_matches)
    if structure_matches:
        if symbol_kind is None and (candidates or local_target is not None):
            member_candidates: set[str] = {*candidates, "data_type_member"}
            if local_target is not None:
                member_candidates.add("local_variable")
            candidates = sorted(member_candidates)
            target_resolution = "ambiguous"
            local_target = None
            limitations.append(
                "Structure member and another project symbol share this identity; specify symbol_kind."
            )
        else:
            local_target = None
            candidates = ["data_type_member"]
            target_canonical = structure_matches[0]
            target_resolution = (
                "resolved" if len(structure_matches) == 1
                and target_canonical.split(".")[0].casefold() not in index.duplicate_data_types
                else "ambiguous"
            )
    elif local_target is not None:
        owner, variable_name, local_resolution = local_target
        if symbol_kind is None and candidates:
            candidates = sorted({*candidates, "local_variable"})
            target_resolution = "ambiguous"
            local_target = None
            limitations.append(
                "POU variable and project symbol share this qualified name; specify symbol_kind."
            )
        else:
            target_resolution, candidates = local_resolution, ["local_variable"]
            target_canonical = f'{owner["name"]}.{variable_name}'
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

    for pou in pous:
        if not should_scan(pou):
            continue
        # Cross-POU formal and member sites are native-only. Never scan an
        # unrelated POU's same-spelled variables as references to this identity.
        member_only = structure_query or (
            local_target is not None and pou["path"] != local_target[0]["path"]
        )
        if member_only:
            member_kind = "data_type_member" if structure_query else "local_variable"
            target_path = local_target[0]["path"] if local_target is not None else None
            textual_member = any(
                item.path == pou["path"] and item.target_kind == member_kind
                and _casefold_equal(item.target, target_canonical)
                and (target_path is None or item.target_path == target_path)
                for item in call_evidence.members
            )
            graph_member = member_kind == "local_variable" and any(
                item.path == pou["path"] and item.target_kind == "pou" and item.target_path == target_path
                and any(_casefold_equal(f"{item.target}.{pin.name}", target_canonical)
                        and not pin.result for pin in item.pins)
                for item in call_evidence.graph_blocks
            )
            if target_resolution != "resolved" or not (textual_member or graph_member):
                continue
            try:
                content = read_pou(project_path, pou["name"])["content"]
            except ToolError as exc:
                skipped.append(f"{pou['name']}: {exc}")
                continue
            references.extend(_native_member_sites(
                call_evidence, pou, content, target_canonical, member_kind, target_path,
            ))
            references.extend(_native_graph_sites(
                call_evidence, pou, content, target_canonical, member_kind, index, target_path,
            ))
            continue
        try:
            content_pou = read_pou(project_path, pou["name"])
            local_names = locals_for(pou["name"])
        except ToolError as exc:
            skipped.append(f"{pou['name']}: {exc}")
            continue

        language = content_pou["language"]
        content = content_pou["content"]
        instance_sites: list[ReferenceSite] = []
        if (_include_instance_calls and local_target is None and target_resolution == "resolved"
                and symbol_kind in (None, "pou")):
            instance_sites = _native_fb_sites(call_evidence, pou, content, target_canonical, index)
            references.extend(instance_sites)
        global_sites = (
            _native_global_sites(call_evidence, pou, content, target_canonical, index)
            if local_target is None and target_resolution == "resolved"
            and symbol_kind in (None, "global_variable") else []
        )
        references.extend(global_sites)
        if (local_target is None and target_resolution == "resolved"
                and symbol_kind in (None, "data_type")):
            references.extend(_native_type_sites(call_evidence, pou, content, target_canonical, index))
        library_sites = (
            _native_library_sites(call_evidence, pou, content, target_canonical)
            if len(library_targets) == 1 else []
        )
        references.extend(library_sites)
        # A qualified archive callable is not a lexical last-segment search.
        if "::" in target_case:
            if target_resolution == "resolved" and len(library_targets) == 1:
                references.extend(_native_graph_sites(
                    call_evidence, pou, content, target_canonical, library_targets[0].kind, index,
                ))
            continue
        if local_target is not None and target_resolution == "resolved":
            references.extend(_native_member_sites(
                call_evidence, pou, content, target_canonical, "local_variable", local_target[0]["path"],
            ))
        native_positions = {
            (site["line"], site["column"]) for site in instance_sites + global_sites + library_sites
        }

        if language in ("ld", "fbd"):
            try:
                envelope = parse_pou_envelope(content, pou["type"], pou["name"], language)
            except ToolError as exc:
                skipped.append(f"{pou['name']}: {exc}")
                continue
            graph_sites = _graph_sites(
                pou_name=pou["name"],
                language=language,
                graph=envelope["graph"],
                target_name=local_target[1] if local_target is not None else target_case,
                index=index,
                local_names=local_names,
                symbol_kind=symbol_kind if local_target is None else None,
            )
            native_kind = "local_variable" if local_target is not None else (
                candidates[0] if len(candidates) == 1 else "unknown"
            )
            qualified_graph = (
                _native_graph_sites(
                    call_evidence, pou, content, target_canonical, native_kind, index,
                    local_target[0]["path"] if local_target is not None else None,
                )
                if target_resolution == "resolved" else []
            )
            positions = {
                (site["rung_id"], site["node_id"], site["kind"].removeprefix("qualified_"))
                for site in qualified_graph
            }
            references.extend(qualified_graph)
            for site in graph_sites:
                if local_target is not None:
                    _qualify_local_site(site, [], local_target[1], target_resolution, index)
                else:
                    if target_resolution == "ambiguous":
                        site["resolution"] = "ambiguous"
                    _qualify_body_site(site, pou["path"], content, target_canonical, index, call_evidence)
                position = (site["rung_id"], site["node_id"], site["kind"].removeprefix("qualified_"))
                if position not in positions:
                    references.append(site)
            continue

        try:
            body_text = _body_text_for_language(content, language, pou["type"], pou["name"])
        except ToolError as exc:
            skipped.append(f"{pou['name']}: {exc}")
            continue

        scan_name = local_target[1] if local_target is not None else target_case
        scan_canonical = local_target[1] if local_target is not None else target_canonical
        scoped_bindings: dict[tuple[int, int], list[NativeScopedSite]] = {}
        if local_target is not None:
            for binding in _native_scoped_sites(call_evidence, pou["path"], content):
                if (binding.kind in ("fb_instance", "library_fb_instance", "library_method")
                        or binding.kind.startswith("local_")) and (
                    _casefold_equal(binding.name, local_target[1])
                ):
                    scoped_bindings.setdefault((binding.line, binding.column), []).append(binding)
        occurrences = _scan_target_occurrences(body_text, scan_name, scan_canonical)
        if local_target is not None:
            # The generic lexical scanner reports the last segment of a
            # dotted chain. Scoped aggregate navigation also needs its root.
            # Only native scope/path evidence promotes these extra candidates.
            roots = [
                (token.start, token.start + len(token.parts[0]), token.parts[0])
                for token in tokenize_qualified_names(body_text)
                if len(token.parts) > 1 and _casefold_equal(token.parts[0], scan_name)
            ]
            occurrences = sorted(set(occurrences + roots))
        for start, end, matched_text in occurrences:
            line, column = _offset_to_line_col(body_text, start)
            if (line, column) in native_positions:
                continue
            if local_target is not None:
                classification = _classify_use(blank_trivia(body_text), start, end, language=language)
                local_site: ReferenceSite = {
                    "pou_name": pou["name"], "pou_language": language, "kind": classification.kind,
                    "line": line, "column": column, "node_id": None, "rung_id": None,
                    "scope": "body", "resolution": "unresolved", "notes": list(classification.notes),
                }
                matches = scoped_bindings.get((line, column), [])
                _qualify_local_site(local_site, matches, local_target[1], target_resolution, index)
                references.append(local_site)
                if (local_site["resolution"] == "resolved" and len(matches) == 1
                        and matches[0].kind in ("local_inout", "local_part_inout")):
                    references.append({**local_site, "kind": "read"})
                continue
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
            _qualify_body_site(site, pou["path"], content, target_canonical, index, call_evidence)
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

    result: FindReferencesResult = {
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

    if native_evidence:
        from openplc_engineering_mcp.openplc.native_project import inspect_native_project

        native = inspect_native_project(
            project_path, query=display_name, kind=target_kind_out, _snapshot=call_evidence.snapshot,
        )
        if native["warnings"]:
            raise ToolError("Native project model is incomplete: " + "; ".join(native["warnings"]))
        result["native_evidence"] = native["evidence"]
        limitations.append(
            "Native evidence is whole-project search and structural impact, not compiler binding proof."
        )
    call_evidence.verify_current()
    return result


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
    call_evidence: NativeCallEvidence,
) -> list[DependencyEdge]:
    """Collect the same qualified and candidate edges in both directions."""
    content_pou = read_pou(project_path, source["name"])
    language = content_pou["language"]
    content = content_pou["content"]
    declared = list_variables(project_path, source["name"])
    local_names = {item["name"].casefold() for item in declared if item["class"] != "external"}
    edges: list[DependencyEdge] = []

    if language in ("ld", "fbd"):
        envelope = parse_pou_envelope(content, source["type"], source["name"], language)
        for name in sorted(names, key=str.casefold):
            for site in _graph_sites(
                pou_name=source["name"],
                language=language,
                graph=envelope["graph"],
                target_name=name,
                index=index,
                local_names=local_names,
            ):
                if site["resolution"] != "resolved" or site["kind"] not in _PROVEN_DEP_KINDS:
                    continue
                _qualify_body_site(site, source["path"], content, name, index, call_evidence)
                edges.append(
                    {"source": source["name"], "target": name, "kind": site["kind"], "site": site}
                )
    elif language not in ("python", "cpp"):
        body_text = _body_text_for_language(content, language, source["type"], source["name"])
        for start, end, name in _occurrence_targets(body_text, names):
            target_resolution, _, target_canonical = _resolve_target(index, name, None)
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
            _qualify_body_site(site, source["path"], content, name, index, call_evidence)
            edges.append(
                {"source": source["name"], "target": name, "kind": site["kind"], "site": site}
            )

    # Use the same qualified graphical call sites for forward and reverse
    # dependencies. Only replace matching candidates at the exact rung/node.
    if language in ("ld", "fbd"):
        for name in sorted(names, key=str.casefold):
            categories = _candidates_for(index, name)
            if len(categories) == 1:
                graph_kind = categories[0]
            elif any(_casefold_equal(item.qualified_name, name) and item.kind == "library_function_block"
                     for item in call_evidence.libraries):
                graph_kind = "library_function_block"
            else:
                continue
            if graph_kind not in (
                "pou", "builtin_function_block", "library_function_block", "global_variable",
            ):
                continue
            native_graph = _native_graph_sites(call_evidence, source, content, name, graph_kind, index)
            graph_positions = {
                (site["rung_id"], site["node_id"], site["kind"].removeprefix("qualified_"))
                for site in native_graph
            }
            edges = [
                edge for edge in edges
                if not (
                    _casefold_equal(edge["target"], name)
                    and (edge["site"]["rung_id"], edge["site"]["node_id"],
                         edge["kind"].removeprefix("qualified_")) in graph_positions
                )
            ]
            edges.extend({"source": source["name"], "target": name, "kind": site["kind"], "site": site}
                         for site in native_graph)

    # Native global sites are authoritative for the exact identity/coordinate.
    # Replace lexical candidates at the same coordinate, preserving other
    # candidates and emitting both potential access roles for VAR_IN_OUT.
    requested = {name.casefold(): name for name in sorted(names)}
    global_targets = {
        binding.name for binding in _native_scoped_sites(call_evidence, source["path"], content)
        if binding.kind.startswith("global_") and binding.name.casefold() in requested
    }
    for target in sorted(global_targets, key=str.casefold):
        name = requested[target.casefold()]
        sites = _native_global_sites(call_evidence, source, content, name, index)
        positions = {(site["line"], site["column"]) for site in sites}
        edges = [
            edge for edge in edges
            if not (_casefold_equal(edge["target"], name)
                    and (edge["site"]["line"], edge["site"]["column"]) in positions)
        ]
        for site in sites:
            edges.append({"source": source["name"], "target": name, "kind": site["kind"], "site": site})

    # An indirect FB call is a dependency on its native declared type, even
    # when the type name never appears in the body. Keep declaration edges too.
    fb_targets = {
        binding.target for binding in _native_scoped_sites(call_evidence, source["path"], content)
        if binding.kind == "fb_instance" and binding.target is not None
        and binding.target.casefold() in requested
    }
    for target in sorted(fb_targets, key=str.casefold):
        name = requested[target.casefold()]
        for site in _native_fb_sites(call_evidence, source, content, name, index):
            edges.append({"source": source["name"], "target": name, "kind": "call", "site": site})

    # Native declaration dependencies include function return types, and
    # retain exactly one declaration-level site per POU/type identity.
    for name in sorted(names, key=str.casefold):
        for site in _native_type_sites(call_evidence, source, content, name, index):
            edges.append({"source": source["name"], "target": name, "kind": "type", "site": site})

    library_targets = {
        binding.target for binding in _native_scoped_sites(call_evidence, source["path"], content)
        if binding.kind in ("library_function", "library_fb_instance", "library_method")
        and binding.target is not None
        and binding.target.casefold() in requested
    }
    for target in sorted(library_targets, key=str.casefold):
        for site in _native_library_sites(call_evidence, source, content, target):
            edges.append({"source": source["name"], "target": target, "kind": "call", "site": site})

    # The IEC interface is structural evidence even for graphical or hybrid bodies.
    # Match the declared type, not arbitrary identifiers in an array bound.
    type_names = index.data_types | index.elementary | index.function_blocks | index.builtin_function_blocks
    for variable in declared:
        declared_type = variable["type"].strip()
        if re.match(r"ARRAY\b", declared_type, re.IGNORECASE):
            element = re.search(r"\bOF\s+([A-Za-z_][A-Za-z0-9_]*)\s*$", declared_type, re.IGNORECASE)
            if element is None:
                continue
            declared_type = element.group(1)
        for name in sorted(names, key=str.casefold):
            if not _casefold_equal(name, declared_type):
                continue
            if not any(_casefold_equal(name, known_type) for known_type in type_names):
                continue
            if _resolve_target(index, name, None)[0] != "resolved":
                continue
            if any(_casefold_equal(edge["target"], name) and edge["kind"] == "type" for edge in edges):
                continue
            site: ReferenceSite = {
                "pou_name": source["name"],
                "pou_language": language,
                "kind": "type",
                "line": None,
                "column": None,
                "node_id": None,
                "rung_id": None,
                "scope": "declaration",
                "resolution": "resolved",
                "notes": [f'Declared variable type references "{name}".'],
            }
            edges.append({"source": source["name"], "target": name, "kind": "type", "site": site})
    return edges


def get_dependencies(project_path: str, pou_name: str) -> GetDependenciesResult:
    """Return outgoing and incoming project-level dependencies for one POU.

    Dependencies distinguish native/structural evidence from candidate body
    relationships. Python/C++ lexical occurrences are excluded. Reverse edges
    use the same resolution rules as outgoing edges.
    """
    if not pou_name.strip():
        raise ToolError("pou_name must not be empty")

    from openplc_engineering_mcp.openplc.execution import get_execution_configuration

    call_evidence = inspect_native_call_sites(project_path)
    pous = list_pous(project_path)
    source = next((item for item in pous if _casefold_equal(item["name"], pou_name)), None)
    if source is None:
        raise ToolError(f'POU not found: "{pou_name}"')

    limitations: list[str] = [
        "Dependencies include candidate body relationships; inspect each site resolution and notes.",
        "Library internals are not expanded; structural types and task bindings are declaration evidence.",
        "Native scoped analysis: " + call_evidence.status,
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
    candidate_names.update(item.qualified_name for item in call_evidence.libraries)

    source_language = source["language"]
    if source_language in ("python", "cpp"):
        limitations.append(
            f'"{pou_name}" is {source_language}; lexical host-language occurrences '
            "are not proven dependencies."
        )
    try:
        dependencies = _dependency_edges_for_names(
            project_path=project_path,
            source=source,
            names=candidate_names,
            index=index,
            call_evidence=call_evidence,
        )
    except ToolError as exc:
        raise ToolError(f'Could not inspect POU "{pou_name}": {exc}') from exc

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
            edges = _dependency_edges_for_names(
                project_path=project_path,
                source=other,
                names={source["name"]},
                index=index,
                call_evidence=call_evidence,
            )
        except ToolError as exc:
            skipped.append(f"{other['name']}: {exc}")
            continue
        reverse.extend(edge for edge in edges if edge["kind"] in _POU_DEP_KINDS)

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
                site["rung_id"],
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
                edge["site"]["column"] or 0,
                edge["source"].casefold(),
                edge["site"]["node_id"] or "",
            )
        )
        return out

    call_evidence.verify_current()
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
