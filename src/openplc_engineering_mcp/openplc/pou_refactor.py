"""Conservative, target-specific POU identity and reference changes.

The D2 reference index supplies proven call sites. It is not a complete
type checker. Additional scans cover the entire recognized engineering
snapshot, including declarations, execution assignments and JSON strings.
Unclassified target occurrences and opaque native code block publication.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from openplc_engineering_mcp.openplc.execution import get_execution_configuration
from openplc_engineering_mcp.openplc.lexical import blank_trivia
from openplc_engineering_mcp.openplc.native_project import inspect_native_call_sites
from openplc_engineering_mcp.openplc.pou_namespace import parse_json_object
from openplc_engineering_mcp.openplc.pou_source import split_source, validate_identity
from openplc_engineering_mcp.openplc.pous import PouContent, PouInfo, list_pous, read_pou
from openplc_engineering_mcp.openplc.references import ReferenceSite, find_references

JsonPath = tuple[str | int, ...]
Span = tuple[int, int]
_JSON_STRING = re.compile(r'"(?:\\.|[^"\\])*"')


def _block(path: str, reason: str) -> ToolError:
    return ToolError(f"POU mutation blocked: {path}: {reason}; inspect references before retrying")


def _text(raw: bytes, path: str) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeError as exc:
        raise _block(path, "source is not valid UTF-8") from exc


def _occurrences(text: str, name: str) -> set[Span]:
    return {match.span() for match in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE)}


def _replace(text: str, spans: set[Span], value: str) -> str:
    for start, end in sorted(spans, reverse=True):
        text = text[:start] + value + text[end:]
    return text


def _strict_code(text: str, path: str) -> str:
    """Refuse incomplete trivia before making exact-offset reference edits."""
    try:
        return blank_trivia(text, strict=True)
    except ValueError as exc:
        raise _block(path, str(exc)) from exc


def _json_strings(value: Any, path: JsonPath = ()) -> Iterator[tuple[JsonPath, bool, str]]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield (*path, key), True, key
            yield from _json_strings(child, (*path, key))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _json_strings(child, (*path, index))
    elif isinstance(value, str):
        yield path, False, value


def _json_spans(text: str, label: str) -> list[tuple[JsonPath, bool, str, Span]]:
    """Bind every literal string token to its parsed JSON path and exact span."""
    value = parse_json_object(text.encode("utf-8"), label)
    result: list[tuple[JsonPath, bool, str, Span]] = []
    try:
        pairs = zip(_json_strings(value), _JSON_STRING.finditer(text), strict=True)
        for (path, key, decoded), token in pairs:
            if json.loads(token.group(0)) != decoded:
                raise _block(label, "JSON string coordinates could not be verified")
            result.append((path, key, decoded, token.span()))
    except ValueError as exc:
        raise _block(label, "JSON string coordinates could not be verified") from exc
    return result


def _graph_has_native_code(strings: list[tuple[JsonPath, bool, str, Span]]) -> bool:
    # Native library block bodies are carried in graph metadata. Their dynamic
    # references cannot be proven from the IEC reference index.
    return any(
        not key and path and path[-1] in ("language", "implementation")
        and value.casefold() in ("python", "cpp", "c++")
        for path, key, value, _ in strings
    )


def _graph_rung_comment(path: JsonPath, key: bool, language: str) -> bool:
    """Only the pinned Editor's rung comment fields are non-executable text."""
    if key:
        return False
    if language == "ld":
        return len(path) == 3 and path[0] == "rungs" and isinstance(path[1], int) and path[2] == "comment"
    return language == "fbd" and path == ("rung", "comment")


def reidentify_source(target: PouInfo, content: str, new_name: str, *, copying: bool) -> str:
    """Change declaration identity and only proven implicit self references."""
    old_name = target["name"]
    language = target["language"]
    pou_type = target["type"]
    path = target["path"]
    envelope = split_source(content, pou_type, old_name, language)
    validate_identity(pou_type, language, new_name, envelope.return_type)
    # Locate the declaration name, not a matching return type or documentation.
    header_pattern = re.compile(
        r"^[\s\ufeff]*(?:PROGRAM|FUNCTION_BLOCK|FUNCTION)[ \t]+(?P<name>[A-Za-z_][A-Za-z0-9_]*)",
        re.IGNORECASE,
    )
    header_match = header_pattern.match(envelope.header)
    if header_match is None or header_match.group("name") != old_name:
        raise _block(path, "declaration identity could not be verified")
    start, end = header_match.span("name")
    if _occurrences(envelope.header[end:], old_name):
        raise _block(path, "self reference in return type")
    if _occurrences(envelope.declarations, old_name):
        raise _block(path, "unresolved self reference in declaration")
    if _occurrences(envelope.declarations, new_name):
        raise _block(path, "new identity would collide with declaration content")

    header = envelope.header[:start] + new_name + envelope.header[end:]
    body = envelope.body
    if language in ("ld", "fbd"):
        strings = _json_spans(body, path)
        identities = [
            span for p, key, value, span in strings if p == ("name",) and not key and value == old_name
        ]
        if len(identities) != 1:
            raise _block(path, "native diagram identity could not be verified")
        if _graph_has_native_code(strings) and not copying:
            raise _block(path, "diagram contains opaque host-language code")
        if any(
            _occurrences(value, old_name) and span not in identities
            and not _graph_rung_comment(p, key, language)
            for p, key, value, span in strings
        ):
            raise _block(path, "unresolved self reference in graphical body")
        if any(
            _occurrences(value, new_name) and not _graph_rung_comment(p, key, language)
            for p, key, value, _ in strings
        ):
            raise _block(path, "new identity would capture an existing name in graphical body")
        body = _replace(body, set(identities), json.dumps(new_name))
    elif language in ("python", "cpp"):
        if _occurrences(body, old_name):
            raise _block(path, "host-language self references are not proven")
        if not copying and body.strip():
            raise _block(path, "dynamic host-language self references cannot be excluded")
    else:
        code = _strict_code(body, path)
        spans = _occurrences(body, old_name)
        if spans and pou_type != "function":
            raise _block(path, "unresolved self reference")
        if _occurrences(body, new_name):
            raise _block(path, "new identity would capture an existing name in body")
        for start, end in spans:
            if code[start:end].casefold() != old_name.casefold():
                raise _block(path, "ambiguous function self reference")
            line_start = max(code.rfind("\n", 0, start), code.rfind(";", 0, start)) + 1
            prefix = code[line_start:start]
            if language == "st":
                proven = not prefix.strip() and re.match(r"\s*:=", code[end:]) is not None
            else:
                proven = re.fullmatch(r"\s*STN?\s+", prefix, re.IGNORECASE) is not None
            if not proven:
                raise _block(path, "function self reference is not a proven return assignment")
        body = _replace(body, spans, new_name)

    result = envelope.documentation + header + envelope.declarations + body + envelope.terminal
    split_source(result, pou_type, new_name, language)
    return result


def _metadata_references(
    root: Path, text: str, old_name: str, new_name: str | None, target: PouInfo,
) -> str:
    replacements: set[Span] = set()
    for path, key, value, span in _json_spans(text, "project.json"):
        if not _occurrences(value, old_name):
            continue
        assignment = (
            not key and target["type"] == "program" and len(path) == 6
            and path[:4] == ("data", "configuration", "resource", "instances")
            and isinstance(path[4], int) and path[5] == "program"
            and value.casefold() == old_name.casefold()
        )
        if new_name is None:
            raise _block("project.json", f"referenced by metadata at {path}")
        if not assignment:
            raise _block("project.json", f"unresolved metadata reference at {path}")
        replacements.add(span)
    if replacements:
        execution = get_execution_configuration(str(root))
        bindings = [
            item for item in execution["program_instances"]
            if item["program"].casefold() == old_name.casefold()
        ]
        if len(bindings) != len(replacements):
            raise _block("project.json", "execution assignment scan disagrees with native metadata")
    return _replace(text, replacements, json.dumps(new_name))


def _position(text: str, line: int, column: int) -> int | None:
    lines = text.splitlines(keepends=True)
    if line < 1 or line > len(lines) or column < 1 or column > len(lines[line - 1]):
        return None
    return sum(len(part) for part in lines[:line - 1]) + column - 1


def _call_replacements(
    root: Path, caller: PouInfo, content: str, body: str, old_name: str,
    sites: list[ReferenceSite], target: PouInfo,
) -> set[Span]:
    path = caller["path"]
    raw_spans = _occurrences(body, old_name)
    if not raw_spans and not sites:
        return set()
    if target["type"] != "function" or caller["language"] not in ("st", "il"):
        raise _block(path, "reference is not a supported textual function call")
    read = read_pou(str(root), caller["name"])
    view = body.strip("\r\n")
    offset = len(body) - len(body.lstrip("\r\n"))
    if read["content"] != content or read["body_text"] != view:
        raise _block(path, "reference coordinates do not match exact source")
    code = _strict_code(body, path)
    proven: set[Span] = set()
    for site in sites:
        line, column = site["line"], site["column"]
        if site["resolution"] != "resolved" or site["kind"] != "call" or line is None or column is None:
            raise _block(path, f"unresolved or ambiguous reference: {site}")
        start = _position(view, line, column)
        if start is None:
            raise _block(path, "invalid reference coordinates")
        span = start + offset, start + offset + len(old_name)
        if span not in raw_spans or code[span[0]:span[1]].casefold() != old_name.casefold():
            raise _block(path, "reference coordinates do not identify a code token")
        proven.add(span)
    if proven != raw_spans:
        raise _block(path, "not every target occurrence has a proven call binding")
    return proven


def _declaration_replacements(text: str, old_name: str, path: str, target: PouInfo) -> set[Span]:
    spans = _occurrences(text, old_name)
    if not spans:
        return set()
    if target["type"] != "function-block":
        raise _block(path, "unresolved interface reference")
    code = _strict_code(text, path)
    proven: set[Span] = set()
    # The simple native declaration form is unambiguous: instance : FBType;
    # Complex declaration types are refused until the native resolver supports them.
    pattern = re.compile(
        rf"^[ \t]*[A-Za-z_]\w*(?:[ \t]*,[ \t]*[A-Za-z_]\w*)*[ \t]*:[ \t]*"
        rf"(?P<type>{re.escape(old_name)})[ \t]*;[ \t]*\r?$",
        re.IGNORECASE | re.MULTILINE,
    )
    for match in pattern.finditer(code):
        proven.add(match.span("type"))
    if spans != proven:
        raise _block(path, "unresolved or ambiguous declared type reference")
    return proven


def _graph_function_replacements(
    root: Path, snapshot: dict[str, bytes], caller: PouInfo, body: str,
    strings: list[tuple[JsonPath, bool, str, Span]], target: PouContent,
    sites: list[ReferenceSite],
) -> set[Span]:
    """Prove and locate only direct, completely connected project-function blocks.

    Native compiler binding is necessary, but navigation results are not edit
    authority. Match the complete set of old-name JSON tokens independently to
    exact node paths and recheck all pin associations against the captured bytes.
    """
    path, old_name, language = caller["path"], target["name"], caller["language"]
    if target["type"] != "function":
        raise _block(path, "graphical references require the native graph refactoring adapter")
    evidence = inspect_native_call_sites(str(root))
    if evidence.snapshot is None or evidence.snapshot.files != snapshot:
        raise _block(path, "native graphical binding is incomplete or has a different revision")
    graph = parse_json_object(body.encode("utf-8"), path)
    spans: set[Span] = set()
    anchors: set[tuple[str, str]] = set()
    for parts, key, value, span in strings:
        if not _occurrences(value, old_name) or _graph_rung_comment(parts, key, language):
            continue
        ld = (language == "ld" and len(parts) == 7 and parts[0] == "rungs"
              and isinstance(parts[1], int) and parts[2] == "nodes" and isinstance(parts[3], int))
        fbd = (language == "fbd" and len(parts) == 6 and parts[:2] == ("rung", "nodes")
               and isinstance(parts[2], int))
        if (key or not (ld or fbd) or parts[-3:] != ("data", "variant", "name")
                or value.casefold() != old_name.casefold()):
            raise _block(path, "unclassified graphical reference")
        try:
            rung = graph["rungs"][parts[1]] if ld else graph["rung"]
            node = rung["nodes"][parts[3] if ld else parts[2]]
            rung_id = rung.get("id", "rung-0" if fbd else None)
            node_id = node["id"]
            variant = node["data"]["variant"]
            pins = variant["variables"]
            if (node["type"] != "block" or variant["type"] != "function"
                    or not isinstance(rung_id, str) or not isinstance(node_id, str)
                    or not isinstance(pins, list)):
                raise ValueError("unexpected block shape")
            expected = [(p["name"].casefold(), p["class"]) for p in pins
                        if p.get("class") in ("input", "output")]
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise _block(path, "invalid graphical block shape") from exc
        matches = [b for b in evidence.graph_blocks if b.path == path and b.node_id == node_id
                   and b.rung_id == rung_id and b.target_kind == "pou"
                   and b.target_path == target["path"] and b.target == old_name and b.instance is None]
        if len(matches) != 1 or not expected or len(expected) != len(set(expected)):
            raise _block(path, "graphical function binding is missing or ambiguous")
        actual = [(pin.name.casefold(), pin.direction) for pin in matches[0].pins]
        if len(actual) != len(expected) or set(actual) != set(expected):
            raise _block(path, "graphical function pin associations are incomplete or ambiguous")
        if (rung_id, node_id) in anchors:
            raise _block(path, "duplicate graphical function identity")
        anchors.add((rung_id, node_id))
        spans.add(span)
    if not spans:
        raise _block(path, "graphical function reference could not be located")
    if any(site["scope"] != "graph" or site["kind"] != "call" or site["resolution"] != "resolved"
           or (site["rung_id"], site["node_id"]) not in anchors for site in sites):
        raise _block(path, "unresolved or additional graphical reference")
    evidence.verify_current()
    return spans


def reference_changes(
    root: Path, snapshot: dict[str, bytes], target: PouContent, new_name: str | None,
) -> dict[str, bytes]:
    """Plan a target-specific rename or prove absence for deletion.

    The general reference index stays partial. This proof accepts only the
    explicitly covered static shapes and refuses unclassified occurrences or
    opaque native code. No files are modified here.
    """
    old_name = target["name"]
    pous = list_pous(str(root))
    by_path = {pou["path"]: pou for pou in pous}
    physical = {path for path in snapshot if path.startswith("pous/")}
    if physical != set(by_path) or len({pou["name"].casefold() for pou in pous}) != len(pous):
        raise _block("pous/", "duplicate, legacy or unreadable POU identities")
    # Indirect FB call sites identify instance tokens, not type tokens. For
    # rename only, retain the existing exact-span proof over ALL declarations
    # and body occurrences; never replace an instance name as a type name.
    # Deletion still receives the full navigation result and refuses references.
    discovered = find_references(
        str(root), old_name, direction="incoming", pou_name=old_name,
        _include_instance_calls=not (target["type"] == "function-block" and new_name is not None),
    )
    if discovered["target"]["resolution"] != "resolved" or discovered["target"]["candidates"] != "pou":
        raise _block(target["path"], "target identity is ambiguous")
    by_caller: dict[str, list[ReferenceSite]] = {}
    for site in discovered["references"]:
        by_caller.setdefault(site["pou_name"], []).append(site)

    changed: dict[str, bytes] = {}
    for path, raw in snapshot.items():
        if path == target["path"]:
            continue  # deletion removes self references; rename handles these separately
        text = _text(raw, path)
        replacement = text
        caller = by_path.get(path)
        if caller is not None:
            envelope = split_source(text, caller["type"], caller["name"], caller["language"])
            sites = by_caller.get(caller["name"], [])
            language = caller["language"]
            if language in ("python", "cpp") and envelope.body.strip():
                raise _block(path, "dynamic host-language references cannot be excluded")
            if _occurrences(envelope.header, old_name):
                raise _block(path, "unresolved reference in declaration header")
            if language in ("ld", "fbd"):
                strings = _json_spans(envelope.body, path)
                if _graph_has_native_code(strings):
                    raise _block(path, "diagram contains opaque host-language code")
                relevant = any(
                    _occurrences(value, old_name) and not _graph_rung_comment(p, key, language)
                    for p, key, value, _ in strings
                )
                if relevant or sites:
                    if new_name is None:
                        raise _block(
                            path, "graphical references require the native graph refactoring adapter",
                        )
                    spans = _graph_function_replacements(
                        root, snapshot, caller, envelope.body, strings, target, sites,
                    )
                    body = _replace(envelope.body, spans, json.dumps(new_name))
                else:
                    body = envelope.body
            else:
                _strict_code(envelope.declarations, path)
                _strict_code(envelope.body, path)
                if new_name is None and (sites or _occurrences(envelope.body, old_name)):
                    raise _block(path, f"referenced by POU {caller['name']}")
                body_spans = _call_replacements(root, caller, text, envelope.body, old_name, sites, target)
                body = _replace(envelope.body, body_spans, new_name or "")
            if new_name is None and _occurrences(envelope.declarations, old_name):
                raise _block(path, "referenced by interface declaration")
            declaration_spans = _declaration_replacements(envelope.declarations, old_name, path, target)
            if new_name is not None and (body != envelope.body or declaration_spans):
                if _occurrences(envelope.declarations + envelope.body, new_name):
                    raise _block(path, "new name could capture an existing caller reference")
                declarations = _replace(envelope.declarations, declaration_spans, new_name)
                replacement = (
                    envelope.documentation + envelope.header + declarations + body + envelope.terminal
                )
                split_source(replacement, caller["type"], caller["name"], language)
        elif path == "project.json":
            replacement = _metadata_references(root, text, old_name, new_name, target)
        elif path.endswith(".json"):
            if any(_occurrences(value, old_name) for _, _, value, _ in _json_spans(text, path)):
                raise _block(path, "unresolved reference in native JSON")
        elif _occurrences(text, old_name):
            raise _block(path, "unresolved reference in engineering source")
        if replacement != text:
            changed[path] = replacement.encode("utf-8")
    return changed
