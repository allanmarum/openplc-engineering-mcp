"""Comment- and string-aware lexical scanning tests."""

from openplc_engineering_mcp.openplc.lexical import (
    blank_trivia,
    find_identifier_occurrences,
    tokenize_identifiers,
)


def test_blank_trivia_removes_block_comments() -> None:
    content = "x := 1; (* y := 2; *) z := 3;"
    blanked = blank_trivia(content)
    assert "y" not in blanked.replace(" ", "")
    # Newlines preserved when present.
    multi = "a := 1;\n(* multi\nline *)\nb := 2;"
    blanked_multi = blank_trivia(multi)
    assert blanked_multi.count("\n") == multi.count("\n")


def test_blank_trivia_removes_line_comments_and_strings() -> None:
    content = "a := 'secret'; // b := 2\nc := 3;"
    blanked = blank_trivia(content)
    assert "secret" not in blanked
    assert "b" not in blanked.splitlines()[1].replace(" ", "")


def test_string_escape_quotes() -> None:
    content = "s := 'it''s'; t := 1;"
    tokens = [token.text for token in tokenize_identifiers(content)]
    assert "s" in tokens
    assert "t" in tokens
    assert "its" not in tokens


def test_find_identifier_case_insensitive() -> None:
    content = "Main := 1;\nmain := 2;\nMAIN := 3;"
    matches = find_identifier_occurrences(content, "main")
    assert len(matches) == 3
    assert matches[0].line == 1
    assert matches[1].line == 2
    assert matches[2].line == 3


def test_find_identifier_ignores_commented_occurrence() -> None:
    content = "a := 1;\n(* main *)\nb := 2;\nmain := 3;"
    matches = find_identifier_occurrences(content, "main")
    assert len(matches) == 1
    assert matches[0].line == 4
