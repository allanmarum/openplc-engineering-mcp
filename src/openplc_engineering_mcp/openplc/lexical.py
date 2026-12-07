"""Comment- and string-aware lexical scanning for conservative reference analysis.

This is intentionally not a general IEC parser. It blanks comments and string
literals so identifier matching does not produce false positives, and reports
line/column positions against the original source.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class CodeToken:
    """One identifier-like token outside comments and string literals."""

    text: str
    line: int  # 1-based
    column: int  # 1-based
    start: int  # 0-based character offset in original content
    end: int


@dataclass(frozen=True)
class QualifiedToken:
    """A dotted qualified name (``Plant.SharedFlag``) outside comments/strings."""

    parts: tuple[str, ...]
    line: int  # 1-based
    column: int  # 1-based
    start: int
    end: int

    @property
    def text(self) -> str:
        return ".".join(self.parts)


def blank_trivia(content: str, *, strict: bool = False) -> str:
    """Mask IEC comments and strings while retaining Python character offsets.

    Follow the pinned native lexical rules (nested comments, both quote styles,
    doubled quotes and dollar escapes). Mutation proofs additionally refuse
    unterminated trivia; inspection masks an unfinished comment or string.
    """
    text = content
    result = list(text)
    cursor = 0
    while cursor < len(text):
        start = cursor
        if text.startswith("(*", cursor):
            cursor += 2
            depth = 1
            while cursor < len(text) and depth:
                if text.startswith("(*", cursor):
                    depth += 1
                    cursor += 2
                elif text.startswith("*)", cursor):
                    depth -= 1
                    cursor += 2
                else:
                    cursor += 1
            if depth and strict:
                raise ValueError("unterminated IEC comment")
        elif text.startswith("//", cursor):
            end = text.find("\n", cursor)
            cursor = len(text) if end < 0 else end
        elif text[cursor] in ("'", '"'):
            quote = text[cursor]
            cursor += 1
            while cursor < len(text):
                if text[cursor] == "$" or text.startswith(quote * 2, cursor):
                    cursor += 2
                elif text[cursor] == quote:
                    cursor += 1
                    break
                else:
                    cursor += 1
            else:
                if strict:
                    raise ValueError("unterminated IEC string")
            if cursor > len(text) and strict:
                raise ValueError("unterminated IEC string escape")
        else:
            cursor += 1
            continue
        for index in range(start, min(cursor, len(text))):
            if text[index] not in "\r\n":
                result[index] = " "
    return "".join(result)


def _line_starts(content: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(content):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _locate(line_starts: list[int], offset: int) -> tuple[int, int]:
    line = 1
    for index in range(len(line_starts) - 1, -1, -1):
        if line_starts[index] <= offset:
            line = index + 1
            break
    column = offset - line_starts[line - 1] + 1
    return line, column


def _is_ident_start(char: str) -> bool:
    return char.isalpha() or char == "_"


def _is_ident_part(char: str) -> bool:
    return char.isalnum() or char == "_"


def tokenize_identifiers(content: str) -> list[CodeToken]:
    """Extract single identifier tokens from code regions only."""
    blanked = blank_trivia(content)
    line_starts = _line_starts(content)
    tokens: list[CodeToken] = []
    index = 0
    n = len(blanked)
    while index < n:
        if _is_ident_start(blanked[index]):
            start = index
            index += 1
            while index < n and _is_ident_part(blanked[index]):
                index += 1
            line, column = _locate(line_starts, start)
            tokens.append(
                CodeToken(
                    text=content[start:index],
                    line=line,
                    column=column,
                    start=start,
                    end=index,
                )
            )
            continue
        index += 1
    return tokens


def tokenize_qualified_names(content: str) -> list[QualifiedToken]:
    """Extract dotted qualified-name chains from code regions only.

    ``Plant.SharedFlag`` is one token with parts ``("Plant", "SharedFlag")``.
    A chain stops at a non-identifier character; ``foo().bar`` does not join
    across the call boundary.
    """
    blanked = blank_trivia(content)
    line_starts = _line_starts(content)
    tokens: list[QualifiedToken] = []
    index = 0
    n = len(blanked)
    while index < n:
        if not _is_ident_start(blanked[index]):
            index += 1
            continue
        start = index
        parts: list[str] = []
        while index < n and _is_ident_start(blanked[index]):
            part_start = index
            index += 1
            while index < n and _is_ident_part(blanked[index]):
                index += 1
            parts.append(content[part_start:index])
            if index + 1 <= n - 1 and blanked[index] == "." and _is_ident_start(blanked[index + 1]):
                index += 1
                continue
            break
        line, column = _locate(line_starts, start)
        tokens.append(
            QualifiedToken(
                parts=tuple(parts),
                line=line,
                column=column,
                start=start,
                end=index,
            )
        )
    return tokens


def find_identifier_occurrences(content: str, name: str) -> list[CodeToken]:
    """Return code-only occurrences of ``name`` (IEC case-insensitive).

    A dotted ``name`` matches full qualified tokens. A simple name matches
    both standalone identifiers and the last segment of a qualified chain
    (so ``SharedFlag`` matches inside ``Plant.SharedFlag``). Each occurrence
    is reported at the matched segment's line/column.
    """
    if not name:
        return []
    needle = name.casefold()
    if "." in name:
        return [
            CodeToken(
                text=token.text,
                line=token.line,
                column=token.column,
                start=token.start,
                end=token.end,
            )
            for token in tokenize_qualified_names(content)
            if token.text.casefold() == needle
        ]

    results: list[CodeToken] = []
    for token in tokenize_qualified_names(content):
        last = token.parts[-1]
        if last.casefold() != needle:
            continue
        # Offset of the last segment inside the chain.
        last_start = token.start
        for part in token.parts[:-1]:
            last_start += len(part) + 1
        last_end = token.end
        line, column = _locate(_line_starts(content), last_start)
        results.append(
            CodeToken(
                text=content[last_start:last_end],
                line=line,
                column=column,
                start=last_start,
                end=last_end,
            )
        )
    results.sort(key=lambda item: item.start)
    return results


def extract_between_keywords(
    content: str,
    start_pattern: str,
    end_keyword: str,
    *,
    start_offset: int = 0,
) -> str | None:
    """Return the slice between the first start match and end keyword after it."""
    import re

    start_match = re.search(start_pattern, content[start_offset:], re.IGNORECASE)
    if start_match is None:
        return None
    body_start = start_offset + start_match.end()
    end_match = re.search(rf"\b{re.escape(end_keyword)}\b", content[body_start:], re.IGNORECASE)
    if end_match is None:
        return None
    return content[body_start : body_start + end_match.start()]
