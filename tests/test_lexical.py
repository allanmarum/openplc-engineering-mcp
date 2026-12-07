"""Comment- and string-aware lexical scanning tests."""

from openplc_engineering_mcp.openplc.lexical import (
    blank_trivia,
    find_identifier_occurrences,
    tokenize_identifiers,
    tokenize_qualified_names,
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


def test_qualified_name_tokenization() -> None:
    content = "Plant.SharedFlag := TRUE;\nOther.x := FALSE;"
    tokens = tokenize_qualified_names(content)
    texts = [token.text for token in tokens]
    assert "Plant.SharedFlag" in texts
    assert "Other.x" in texts


def test_find_qualified_and_simple_member() -> None:
    content = "Plant.SharedFlag := TRUE;\nSharedFlag := FALSE;"
    qualified = find_identifier_occurrences(content, "Plant.SharedFlag")
    assert len(qualified) == 1
    assert qualified[0].column == 1

    simple = find_identifier_occurrences(content, "SharedFlag")
    # Both the member segment inside the qualified name and the standalone use.
    assert len(simple) == 2
    assert simple[0].column == 7  # inside Plant.SharedFlag
    assert simple[1].line == 2


def test_call_boundary_does_not_join_qualified_name() -> None:
    content = "foo().bar := 1;"
    tokens = tokenize_qualified_names(content)
    texts = [token.text for token in tokens]
    assert "foo" in texts
    assert "bar" in texts
    assert "foo().bar" not in texts


def test_nested_comments_and_iec_string_escapes_preserve_offsets() -> None:
    text = "a := 1; (* nested (* ignored *) hidden *)\r\nb := 'a$'END_VAR'; c := \"END_PROGRAM\"; d := 2;"
    masked = blank_trivia(text)
    assert len(masked) == len(text)
    assert masked.count("\r\n") == 1
    assert [t.text for t in tokenize_identifiers(text)] == ["a", "b", "c", "d"]


def test_strict_trivia_rejects_incomplete_iec() -> None:
    import pytest

    for source in ("(* unfinished", "'unfinished", '"unfinished$'):
        with pytest.raises(ValueError, match="unterminated"):
            blank_trivia(source, strict=True)
        assert not blank_trivia(source).strip()
