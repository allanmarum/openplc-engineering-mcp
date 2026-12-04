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


def blank_trivia(content: str) -> str:
    """Return content with comments and string literals replaced by spaces.

    Newlines inside multi-line comments are preserved so line numbers stay
    aligned. Nested block comments are not supported (IEC has none).
    """
    out = list(content)
    i = 0
    n = len(content)
    in_string = False
    in_line_comment = False
    in_block_comment = False

    while i < n:
        if in_line_comment:
            if content[i] == "\n":
                in_line_comment = False
            else:
                out[i] = " "
            i += 1
            continue
        if in_block_comment:
            if content.startswith("*)", i):
                out[i] = " "
                out[i + 1] = " "
                i += 2
                in_block_comment = False
                continue
            if content[i] != "\n":
                out[i] = " "
            i += 1
            continue
        if in_string:
            if content[i] == "'":
                # IEC escapes a quote by doubling it.
                if i + 1 < n and content[i + 1] == "'":
                    out[i] = " "
                    out[i + 1] = " "
                    i += 2
                    continue
                out[i] = " "
                in_string = False
                i += 1
                continue
            if content[i] != "\n":
                out[i] = " "
            i += 1
            continue

        if content.startswith("(*", i):
            out[i] = " "
            out[i + 1] = " "
            i += 2
            in_block_comment = True
            continue
        if content.startswith("//", i):
            out[i] = " "
            out[i + 1] = " "
            i += 2
            in_line_comment = True
            continue
        if content[i] == "'":
            out[i] = " "
            in_string = True
            i += 1
            continue
        i += 1

    return "".join(out)


def _line_starts(content: str) -> list[int]:
    starts = [0]
    for index, char in enumerate(content):
        if char == "\n":
            starts.append(index + 1)
    return starts


def _locate(line_starts: list[int], offset: int) -> tuple[int, int]:
    # Binary search would be fine; linear is enough for project-sized sources.
    line = 1
    for index in range(len(line_starts) - 1, -1, -1):
        if line_starts[index] <= offset:
            line = index + 1
            break
    column = offset - line_starts[line - 1] + 1
    return line, column


def tokenize_identifiers(content: str) -> list[CodeToken]:
    """Extract identifier tokens from code regions only."""
    blanked = blank_trivia(content)
    line_starts = _line_starts(content)
    tokens: list[CodeToken] = []
    index = 0
    n = len(blanked)
    while index < n:
        char = blanked[index]
        if char.isalpha() or char == "_":
            start = index
            index += 1
            while index < n and (blanked[index].isalnum() or blanked[index] == "_"):
                index += 1
            text = content[start:index]
            line, column = _locate(line_starts, start)
            tokens.append(
                CodeToken(
                    text=text,
                    line=line,
                    column=column,
                    start=start,
                    end=index,
                )
            )
            continue
        index += 1
    return tokens


def find_identifier_occurrences(content: str, name: str) -> list[CodeToken]:
    """Return code-only identifier occurrences of ``name`` (IEC case-insensitive)."""
    if not name:
        return []
    needle = name.casefold()
    return [token for token in tokenize_identifiers(content) if token.text.casefold() == needle]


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
