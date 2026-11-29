from mcp_dispatch.tables import render


def test_tables_align_wide_and_combining_characters_by_terminal_columns():
    assert list(render(("name", "text"), [("漢", "one"), ("e\u0301", "two")], 13)) == [
        "name | text",
        "-----+-----",
        "漢   | one",
        "e\u0301    | two",
    ]


def test_a_word_wider_than_the_terminal_is_kept_whole_on_its_own_line():
    word = "x" * 61
    lines = list(render(("name", "text"), [(word, "Description")], 60))
    assert [line for line in lines if len(line) > 60] == [word]
    assert any(line.strip() == "Description" for line in lines)
