"""Skill files: the header, the index made from the headers, the ranking."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_dispatch.skills import (
    STANDARD_NAMES,
    Skill,
    example_calls,
    files,
    line,
    rank,
    read,
    scan,
    split,
)
from tests.helpers import skill_text, write_skill

TITLE = "the header needs `title: <one line>`"
SUMMARY = "the header needs `summary: <one line>`"
ANSWERS = (
    "the header needs `answers:` with one or more `- <question>` lines, the"
    " questions this skill answers"
)
NAME = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md; rename the file"
)


# --- the header -----------------------------------------------------------------


def test_a_file_is_split_into_its_header_and_its_body():
    header, body = split(
        "---\n"
        "title: Lend a book\n"
        "summary: record who borrowed a book\n"
        "---\n"
        "\n"
        "# Lend a book\n"
        "\n"
        "Ask first.\n"
        "---\n"
        "After the line.\n"
        "\n"
    )
    assert header == {"title": "Lend a book", "summary": "record who borrowed a book"}
    # the body starts and ends with text, and a later `---` is the body's own
    assert body == "# Lend a book\n\nAsk first.\n---\nAfter the line."


def test_a_value_is_the_rest_of_its_line_with_or_without_quotes():
    header, body = split(
        "---\n"
        "plain: who has it: and since when\n"
        'double: "in double quotes"\n'
        "single: 'in single quotes'\n"
        "padded:     to the left and the right   \n"
        'half: "open\n'
        "other-key_2: kept though nothing asks for it\n"
        " --- \n"
    )
    assert header == {
        "plain": "who has it: and since when",
        "double": "in double quotes",
        "single": "in single quotes",
        "padded": "to the left and the right",
        "half": '"open',
        "other-key_2": "kept though nothing asks for it",
    }
    assert body == ""


def test_a_list_is_written_in_brackets_or_as_item_lines():
    header, _ = split(
        "---\n"
        "tags: [books, 'lending', \"the shelf\"]\n"
        "none: []\n"
        "answers:\n"
        "  - how do I lend a book?\n"
        "- 'who has a book right now?'\n"
        "empty:\n"
        "---\n"
    )
    assert header == {
        "tags": ["books", "lending", "the shelf"],
        "none": [],
        "answers": ["how do I lend a book?", "who has a book right now?"],
        "empty": [],
    }


def test_comments_and_blank_lines_of_a_header_are_skipped():
    header, _ = split(
        "---\n"
        "# what the search matches\n"
        "title: Lend a book\n"
        "\n"
        "answers:\n"
        "   # in the words of whoever asks\n"
        "  - how do I lend a book?\n"
        "   \n"
        "  - who has it?\n"
        "---\n"
    )
    assert header == {
        "title": "Lend a book",
        "answers": ["how do I lend a book?", "who has it?"],
    }


@pytest.mark.parametrize(
    "text",
    [
        "",
        "\n\n",
        "\ufeff",
        "# Lend a book\n",
        "\ufeff# Lend a book\n---\ntitle: x\n---\n",
        "title: Lend a book\n---\n",
        "\n\ntitle: Lend a book\n---\n",
    ],
)
def test_a_file_that_does_not_start_with_a_header_is_refused(text):
    with pytest.raises(ValueError) as caught:
        split(text)
    assert str(caught.value) == "the file does not start with a header (a line `---`)"


@pytest.mark.parametrize(
    "before", ["\n", "\n\n  \n\t\n", "\ufeff", "\ufeff\n\n", "\r\n"]
)
def test_a_byte_order_mark_and_blank_lines_before_the_header_are_no_part_of_it(before):
    header, body = split(f"{before}---\ntitle: x\n---\n\nAsk first.\n")
    assert header == {"title": "x"} and body == "Ask first."


def test_a_file_saved_with_a_byte_order_mark_is_a_skill_like_any_other(tmp_path):
    file = tmp_path / "lend-a-book.md"
    file.write_text(skill_text(), encoding="utf-8-sig")
    assert file.read_bytes().startswith(b"\xef\xbb\xbf---\n")
    skill, problems = read("shelf", file, STANDARD_NAMES)
    assert problems == []
    assert (skill.name, skill.title) == ("lend-a-book", "Lend a book")
    assert skill.text == "Ask who wants it, then lend it."


def test_a_header_that_is_not_closed_is_refused():
    with pytest.raises(ValueError) as caught:
        split("---\ntitle: Lend a book\n\n# Lend a book\n")
    assert str(caught.value) == "the header is not closed (a second line `---`)"


@pytest.mark.parametrize(
    ("header", "number", "refused"),
    [
        ("title: x\njust some words", 3, "just some words"),
        ("title: x\n  summary: indented", 3, "  summary: indented"),
        ("- an item of no key", 2, "- an item of no key"),
        ("answers:\n  -no space", 3, "  -no space"),
        ("# a comment\n\n2nd: a key starts with a letter", 4, "2nd: a key starts"),
    ],
)
def test_a_header_line_that_is_not_understood_is_refused_with_its_number(
    header, number, refused
):
    with pytest.raises(ValueError) as caught:
        split(f"---\n{header}\n---\n")
    message = str(caught.value)
    assert message.startswith(f"line {number} of the header is not understood: ")
    assert message.endswith(repr(header.splitlines()[-1])) and refused in message


def test_a_key_with_a_value_and_a_list_is_refused():
    with pytest.raises(ValueError) as caught:
        split("---\ntitle: Lend a book\n  - and an item\n---\n")
    assert str(caught.value) == "line 3: `title` has a value and a list"


# --- one file, one directory ----------------------------------------------------


def test_a_skill_is_read_from_its_file(tmp_path):
    answers = ["how do I lend a book to someone?", "who has a book right now?"]
    file = write_skill(tmp_path, "lend-a-book", answers=answers)
    skill, problems = read("shelf", file, STANDARD_NAMES)
    assert problems == []
    assert skill == Skill(
        name="lend-a-book",
        package="shelf",
        title="Lend a book",
        summary="record who borrowed a book and get it back",
        answers=tuple(answers),
        uses=(),
        file=file,
    )
    assert line(skill) == (
        "- lend-a-book (shelf): Lend a book: record who borrowed a book and get it back"
    )


def test_uses_lists_each_path_of_the_example_calls_once(tmp_path):
    body = (
        '1. Find it: search {"q": "dune", "t": "book"}\n'
        '2. Lend it: create {"path": "shelf/lend", "book": "b1", "to": "mira"}\n'
        '3. Look: get {"path": "shelf/show", "book": "b1"}\n'
        '4. And the next: create {"path": "shelf/lend", "book": "b2", "to": "mira"}\n'
        '5. Or any of hers: search {"q": "herbert"}\n'
        '6. Both: destroy {"calls": [{"path": "shelf/remove", "book": "b1"},'
        ' {"path": "shelf/show", "book": "b1"}]}\n'
    )
    file = write_skill(tmp_path, "lend-a-book", body=body)
    skill, problems = read("shelf", file, STANDARD_NAMES)
    assert problems == []
    assert skill.uses == ("search", "shelf/lend", "shelf/show", "shelf/remove")


def test_only_calls_of_the_tools_named_are_examples(tmp_path):
    body = 'read {"path": "notes/show"}, not get {"path": "shelf/show"} or get {"q": 1}'
    file = write_skill(tmp_path, "show-a-note", body=body)
    skill, problems = read("notes", file, ("read", "search"))
    assert problems == [] and skill.uses == ("notes/show",)


@pytest.mark.parametrize(
    ("header", "wrong"),
    [
        ("summary: s\nanswers:\n  - how?", [TITLE]),
        ("title:\nsummary: s\nanswers:\n  - how?", [TITLE]),
        ('title: ""\nsummary: s\nanswers:\n  - how?', [TITLE]),
        ("title:\n  - a list\nsummary: s\nanswers:\n  - how?", [TITLE]),
        ("title: t\nanswers:\n  - how?", [SUMMARY]),
        ("title: t\nsummary:\nanswers:\n  - how?", [SUMMARY]),
        ("title: t\nsummary: [a, b]\nanswers:\n  - how?", [SUMMARY]),
        ("title: t\nsummary: s", [ANSWERS]),
        ("title: t\nsummary: s\nanswers:", [ANSWERS]),
        ("title: t\nsummary: s\nanswers: []", [ANSWERS]),
        ("title: t\nsummary: s\nanswers: how do I lend a book?", [ANSWERS]),
        ("title: t\nsummary: s\nanswers:\n  - how?\n  - ''", [ANSWERS]),
        ("", [TITLE, SUMMARY, ANSWERS]),
    ],
)
def test_what_a_header_lacks_is_said_field_by_field(tmp_path, header, wrong):
    file = tmp_path / "lend-a-book.md"
    file.write_text(f"---\n{header}\n---\nAsk first.\n", encoding="utf-8")
    skill, problems = read("shelf", file, STANDARD_NAMES)
    assert skill is None
    assert problems == [f"shelf: skills/lend-a-book.md: {one}" for one in wrong]


def test_a_header_that_cannot_be_split_is_a_problem_of_its_file(tmp_path):
    file = tmp_path / "lend-a-book.md"
    file.write_text("---\ntitle: Lend a book\n", encoding="utf-8")
    assert read("shelf", file, STANDARD_NAMES) == (
        None,
        [
            "shelf: skills/lend-a-book.md: the header is not closed (a second line `---`)"
        ],
    )


def test_a_broken_example_call_in_the_body_is_a_problem(tmp_path):
    call = 'create {"path": "shelf/lend", "book": }'
    file = write_skill(tmp_path, "lend-a-book", body=f"Lend it: {call}")
    assert read("shelf", file, STANDARD_NAMES) == (
        None,
        [
            f"shelf: skills/lend-a-book.md: the example `{call}` is not JSON:"
            " Expecting value at `}`"
        ],
    )
    file = write_skill(tmp_path, "lend-a-book", body='Lend it: create {"book": "b1"}')
    assert read("shelf", file, STANDARD_NAMES) == (
        None,
        ["shelf: skills/lend-a-book.md: an example call has no path: {'book': 'b1'}"],
    )
    # with a header that lacks something, both are said
    file.write_text(
        '---\ntitle: t\nsummary: s\n---\nget {"path": }\n', encoding="utf-8"
    )
    _, problems = read("shelf", file, STANDARD_NAMES)
    assert problems == [
        f"shelf: skills/lend-a-book.md: {ANSWERS}",
        'shelf: skills/lend-a-book.md: the example `get {"path": }` is not JSON:'
        " Expecting value at `}`",
    ]


# --- an example that is not JSON ------------------------------------------------

#: what is added where the decoder stopped at a blank that is no string
BLANK = (
    ". An example is the call as it is sent. A blank to fill is a string, quotes"
    ' included: "<the id>". A number or true/false has no blank: write a real'
    " value, e.g. 5"
)
#: said in the library's words, since the decoder's differ between Pythons
COMMA_IN_AN_OBJECT = COMMA_IN_A_LIST = (
    "a comma stands before a closing bracket; take it out"
)
NUMBER = (
    'create {"path": "stock/set", "name": "<the item\'s name>", "count": <how many>}'
)


def not_json(text: str) -> str:
    """What is said of the one example in a text, which is not JSON."""
    with pytest.raises(ValueError) as caught:
        list(example_calls(text))
    return str(caught.value)


@pytest.mark.parametrize(
    ("example", "reason"),
    [
        # a blank for a number, for a yes or no, for a key
        (NUMBER, f"Expecting value at `<how many>}}`{BLANK}"),
        (
            'create {"path": "shelf/add", "title": "Dune", "used": <true or false>}',
            f"Expecting value at `<true or false>}}`{BLANK}",
        ),
        (
            'get {<the key>: "b1"}',
            "Expecting property name enclosed in double quotes at"
            f' `<the key>: "b1"}}`{BLANK}',
        ),
        # what Python writes and JSON does not
        (
            "get {'path': 'shelf/show'}",
            "Expecting property name enclosed in double quotes at"
            " `'path': 'shelf/show'}`",
        ),
        (
            'get {"path": "shelf/show", "book": b1}',
            "Expecting value at `b1}`",
        ),
        (
            'get {"path": "shelf/show", "lent": True}',
            "Expecting value at `True}`",
        ),
        ('get {"path": "shelf/show",}', COMMA_IN_AN_OBJECT),
        ('create {"path": "shelf/add", "tags": ["sf",]}', COMMA_IN_A_LIST),
        # a sign that is missing
        (
            'get {"path": "shelf/show" "book": "b1"}',
            'Expecting \',\' delimiter at `"book": "b1"}`',
        ),
        (
            'get {"path": "shelf/show", "book": }',
            "Expecting value at `}`",
        ),
    ],
)
def test_an_example_that_is_not_json_is_shown_with_the_reason_and_the_place(
    example, reason
):
    said = f"the example `{example}` is not JSON: {reason}"
    assert not_json(example) == said
    # where it stands on its line, the words before it are no part of it
    assert not_json(f"1. Do it: {example}\n2. Look at it.\n") == said


def test_a_string_that_is_not_closed_is_said_to_start_where_it_does():
    example = 'get {"path": "shelf/show", "book": "b1}'
    assert not_json(example) == (
        f'the example `{example}` is not JSON: Unterminated string starting at `"b1}}`'
    )
    # where a line follows, the decoder stops at the line break
    assert not_json(f"{example}\nThen lend it.\n") == (
        f"the example `{example}` is not JSON: a string goes on past the end of"
        ' its line. Close it with `"`; a line break inside a string is written \\n'
    )


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_what_python_reads_as_a_number_and_json_does_not_is_not_json(constant):
    example = f'create {{"path": "stock/set", "count": {constant}}}'
    assert not_json(f"Set it: {example}\n") == (
        f"the example `{example}` is not JSON: {constant} is not a JSON value;"
        " write a number"
    )


def test_how_a_blank_is_written_is_said_only_where_the_decoder_stopped_at_one():
    # this blank is a string, as a blank is: what is wrong comes after it
    example = 'create {"path": "shelf/lend", "book": "<the book\'s id>", "to": mira}'
    assert not_json(example) == (
        f"the example `{example}` is not JSON: Expecting value at `mira}}`"
    )
    assert not_json(NUMBER).endswith(f"at `<how many>}}`{BLANK}")
    # the first place the decoder stops is the one that is said
    both = 'create {"path": "stock/set", "count": <how many>, "name": gloves}'
    assert not_json(both) == (
        f"the example `{both}` is not JSON: Expecting value at"
        f' `<how many>, "name": glov`{BLANK}'
    )


def test_an_example_is_shown_from_the_tools_name_to_the_end_of_its_line():
    text = 'First get {"path": "shelf/show", "book": b1} and then lend it.\nMore.'
    assert not_json(text) == (
        'the example `get {"path": "shelf/show", "book": b1} and then lend it.` is'
        " not JSON: Expecting value at `b1} and then lend it.`"
    )
    # one that goes over several lines by its first line, whichever line is wrong
    text = (
        'Set it: create {"path": "stock/set",\n'
        '    "name": "nitrile gloves M",\n'
        '    "count": <how many>,\n'
        '    "unit": "boxes"}\n'
        "Then look at it.\n"
    )
    assert not_json(text) == (
        'the example `create {"path": "stock/set",` is not JSON: Expecting value at'
        f" `<how many>,`{BLANK}"
    )


def test_an_example_of_more_than_200_characters_is_cut():
    def example(title: str) -> str:
        return f'create {{"path": "shelf/add", "title": "{title}", "pages": many}}'

    room = 200 - len(example(""))
    whole = example("x" * room)
    assert len(whole) == 200
    assert not_json(whole) == (
        f"the example `{whole}` is not JSON: Expecting value at `many}}`"
    )
    longer = example("x" * (room + 1))
    assert not_json(longer) == (
        f"the example `{longer[:200]}...` is not JSON: Expecting value at `many}}`"
    )
    assert longer[:200].endswith('"pages": many') and len(longer) == 201


def test_the_place_is_at_most_24_characters_and_ends_with_its_line():
    assert not_json(
        'get {"path": "shelf/show", "book": the id of the book that is lent}'
    ) == (
        'the example `get {"path": "shelf/show", "book": the id of the book that is'
        " lent}` is not JSON: Expecting value at `the id of the book that`"
    )
    assert not_json('get {"path": "shelf/show", "book": b1\n}') == (
        'the example `get {"path": "shelf/show", "book": b1` is not JSON: Expecting'
        " value at `b1`"
    )


def test_an_example_that_is_not_closed_is_said_to_stop_where_the_text_ends():
    for text in ('get {"path": "shelf/show"', 'Look: get {"path": "shelf/show"  \n\n'):
        assert not_json(text) == (
            'the example `get {"path": "shelf/show"` is not JSON: Expecting \',\''
            " delimiter where the text ends"
        )
    assert not_json("get {") == (
        "the example `get {` is not JSON: Expecting property name enclosed in"
        " double quotes where the text ends"
    )
    # where the text goes on, the place is where the decoder stopped in it
    assert not_json('Look: get {"path": "shelf/show"\nThen lend it.\n') == (
        'the example `get {"path": "shelf/show"` is not JSON: Expecting \',\''
        " delimiter at `Then lend it.`"
    )


@pytest.mark.parametrize(
    ("call", "shown"),
    [
        (
            'create {"calls": {"path": "shelf/lend", "book": "b1"}}',
            "{'calls': {'path': 'shelf/lend', 'book': 'b1'}}",
        ),
        ('create {"calls": [1, 2]}', "{'calls': [1, 2]}"),
        ('create {"calls": 5}', "{'calls': 5}"),
        ('create {"calls": null}', "{'calls': None}"),
        ('create {"calls": []}', "{'calls': []}"),
        ('search {"calls": {"q": "dune"}}', "{'calls': {'q': 'dune'}}"),
        ('search {"calls": ["dune"]}', "{'calls': ['dune']}"),
        ('search {"calls": []}', "{'calls': []}"),
    ],
)
def test_calls_in_an_example_that_are_no_list_of_calls_are_a_problem(
    tmp_path, call, shown
):
    """Both the parser and the skill reader reject invalid batch contents."""
    said = f'"calls" in an example is a list of one or more calls: {shown}'
    _assert_example_problem(tmp_path, call, said)


@pytest.mark.parametrize(
    ("call", "shown"),
    [
        (
            'get {"path": "shelf/show", "calls": [{"path": "shelf/show", "book": "b1"}]}',
            "{'path': 'shelf/show', 'calls': [{'path': 'shelf/show', 'book': 'b1'}]}",
        ),
        (
            'get {"calls": [{"path": "shelf/show"}], "book": "b1"}',
            "{'calls': [{'path': 'shelf/show'}], 'book': 'b1'}",
        ),
        (
            'search {"q": "dune", "calls": [{"q": "emma"}]}',
            "{'q': 'dune', 'calls': [{'q': 'emma'}]}",
        ),
        # whatever `calls` holds: that it does not stand alone is said first
        (
            'create {"calls": [], "path": "shelf/lend"}',
            "{'calls': [], 'path': 'shelf/lend'}",
        ),
    ],
)
def test_calls_in_an_example_stand_alone(tmp_path, call, shown):
    """Sibling keys invalidate the whole batch before inner calls are checked."""
    said = (
        '"calls" stands alone in an example, each call inside it with its own'
        f" arguments: {shown}"
    )
    _assert_example_problem(tmp_path, call, said)


def _assert_example_problem(tmp_path, call, said):
    with pytest.raises(ValueError) as caught:
        list(example_calls(call))
    assert str(caught.value) == said
    file = write_skill(tmp_path, "lend-a-book", body=f"Lend it: {call}")
    assert read("shelf", file, STANDARD_NAMES) == (
        None,
        [f"shelf: skills/lend-a-book.md: {said}"],
    )


@pytest.mark.parametrize("name", ["Keep-Stock", "Keep", "KEEP-STOCK", "keepStock"])
def test_a_file_whose_name_is_not_in_lower_case_is_a_problem(tmp_path, name):
    file = write_skill(tmp_path, name)
    assert read("shelf", file, STANDARD_NAMES) == (
        None,
        [f"shelf: skills/{name}.md: {NAME}"],
    )
    assert scan("shelf", tmp_path, STANDARD_NAMES) == (
        [],
        [f"shelf: skills/{name}.md: {NAME}"],
    )
    # with a header that lacks something, both are said
    file.write_text("---\ntitle: Keep the stock\n---\n", encoding="utf-8")
    assert read("shelf", file, STANDARD_NAMES)[1] == [
        f"shelf: skills/{name}.md: {one}" for one in (NAME, SUMMARY, ANSWERS)
    ]


@pytest.mark.parametrize(
    ("text", "header"),
    [
        (
            "---\ntitle: Keep the stock\n",
            "the header is not closed (a second line `---`)",
        ),
        ("# Keep the stock\n", "the file does not start with a header (a line `---`)"),
        (
            "---\ntitle: Keep the stock\njust some words\n---\n",
            "line 3 of the header is not understood: 'just some words'",
        ),
    ],
)
def test_a_badly_named_file_whose_header_cannot_be_split_has_both_problems(
    tmp_path, text, header
):
    file = tmp_path / "Keep-Stock.md"
    file.write_text(text, encoding="utf-8")
    # the name first: both are said in one round
    assert read("shelf", file, STANDARD_NAMES) == (
        None,
        [
            f"shelf: skills/Keep-Stock.md: {NAME}",
            f"shelf: skills/Keep-Stock.md: {header}",
        ],
    )


@pytest.mark.parametrize("name", ["keep stock", "keep.stock", "-keep", "_keep", "kéep"])
def test_a_file_whose_name_is_not_made_of_a_to_z_0_to_9_hyphen_underscore_is_a_problem(
    tmp_path, name
):
    skill, problems = read("shelf", write_skill(tmp_path, name), STANDARD_NAMES)
    assert skill is None
    assert problems == [f"shelf: skills/{name}.md: {NAME}"]


@pytest.mark.parametrize(
    "name", ["keep-stock", "keep", "k", "keep_stock", "2-keep", "9"]
)
def test_a_file_named_in_lower_case_letters_digits_hyphens_underscores_is_a_skill(
    tmp_path, name
):
    skill, problems = read("shelf", write_skill(tmp_path, name), STANDARD_NAMES)
    assert problems == [] and skill.name == name


def test_a_directory_is_scanned_for_its_skill_files(tmp_path):
    assert scan("shelf", tmp_path, STANDARD_NAMES) == ([], [])
    back = write_skill(tmp_path, "return-a-book", title="Return a book")
    lend = write_skill(tmp_path, "lend-a-book")
    (tmp_path / "broken.md").write_text("# no header\n", encoding="utf-8")
    (tmp_path / "half.md").write_text("---\ntitle: Half\n---\n", encoding="utf-8")
    # what is no markdown file of this directory is no skill
    (tmp_path / "notes.txt").write_text(skill_text(), encoding="utf-8")
    write_skill(tmp_path / "deeper", "hidden")
    assert [file.name for file in files(tmp_path)] == [
        "broken.md",
        "half.md",
        "lend-a-book.md",
        "return-a-book.md",
    ]
    found, problems = scan("shelf", tmp_path, STANDARD_NAMES)
    assert [(skill.name, skill.file) for skill in found] == [
        ("lend-a-book", lend),
        ("return-a-book", back),
    ]
    assert problems == [
        "shelf: skills/broken.md: the file does not start with a header (a line `---`)",
        f"shelf: skills/half.md: {SUMMARY}",
        f"shelf: skills/half.md: {ANSWERS}",
    ]


def test_the_text_of_a_skill_is_its_body_read_when_it_is_asked_for(tmp_path):
    file = write_skill(tmp_path, "lend-a-book", body="# Lend a book\n\nAsk first.\n")
    skill, _ = read("shelf", file, STANDARD_NAMES)
    assert skill.text == "# Lend a book\n\nAsk first."
    file.write_text(skill_text(title="Changed", body="Ask twice."), encoding="utf-8")
    assert skill.text == "Ask twice."
    # what was loaded stays as it was loaded
    assert skill.title == "Lend a book"
    file.unlink()
    with pytest.raises(FileNotFoundError):
        skill.text  # noqa: B018


# --- the ranking ----------------------------------------------------------------


def a_skill(name: str, title: str = "", summary: str = "", *answers: str) -> Skill:
    return Skill(name, "shelf", title, summary, answers, (), Path(f"{name}.md"))


def names(found: list[Skill]) -> list[str]:
    return [skill.name for skill in found]


def test_a_word_counts_three_in_name_or_title_two_in_an_answer_one_in_the_summary():
    skills = [
        a_skill("in-summary", "Give", "borrow"),
        a_skill("in-answer", "Give", "", "borrow"),
        a_skill("in-title", "Borrow"),
        a_skill("borrow", "Give"),
        a_skill("in-all", "Borrow", "borrow", "borrow"),
        a_skill("in-none", "Give", "give", "give"),
    ]
    assert names(rank(skills, "borrow")) == [
        "in-all",  # 3 + 2 + 1
        "borrow",  # 3, and before in-title by its name
        "in-title",  # 3
        "in-answer",  # 2
        "in-summary",  # 1
    ]
    # in the summary and an answer together as much as in the title
    skills = [a_skill("b", "Borrow"), a_skill("a", "Give", "borrow", "borrow")]
    assert names(rank(skills, "borrow")) == ["a", "b"]


def test_each_word_asked_for_counts_and_only_the_best_answer_does():
    skills = [
        a_skill("f-both-in-summary", "Give", "lend a book"),  # 1 + 1
        a_skill("e-one-in-an-answer", "Give", "", "lend"),  # 2
        a_skill("d-one-in-each-answer", "Give", "", "lend", "book"),  # 2, not 4
        a_skill("c-one-in-title", "Lend"),  # 3
        a_skill("b-both-in-one-answer", "Give", "", "how do I lend a book?"),  # 4
        a_skill("lend-book", "Lend a book"),  # 3 + 3: once for name and title
    ]
    assert names(rank(skills, "lend book")) == [
        "lend-book",
        "b-both-in-one-answer",
        "c-one-in-title",
        "d-one-in-each-answer",
        "e-one-in-an-answer",
        "f-both-in-summary",
    ]


def test_words_are_matched_whole_whatever_their_case_and_the_signs_around_them():
    skill = a_skill("lend-a-book", "Lend a Book", "", "Who has it?")
    assert rank([skill], "LEND, please!") == [skill]
    assert rank([skill], "it-HAS/who") == [skill]
    assert rank([skill], "lending books") == []
    assert rank([skill], "") == []


def test_words_that_say_nothing_match_nothing():
    skill = a_skill(
        "how-to", "How do I do this", "what it is for", "how do I do it with my own?"
    )
    assert rank([skill], "how do I do this with my") == []
    assert rank([skill], "what is it for, and for who?") == []
    assert rank([skill], "how do I get my own") == [skill]


def test_skills_that_match_alike_come_in_the_order_of_their_names():
    skills = [a_skill(name, "Lend a book") for name in ("c", "a", "b")]
    assert names(rank(skills, "lend")) == ["a", "b", "c"]
    assert names(rank(reversed(skills), "book")) == ["a", "b", "c"]


def test_a_tool_name_that_ends_a_longer_word_or_path_is_not_an_example():
    text = 'The path shelf/get {"q": 1} and forget {"q": 2} are not calls.'
    assert list(example_calls(text)) == []


def test_configure_meaning_sets_embedder_and_cache_dir_until_reset(
    stock, tmp_path, monkeypatch
):
    """Public configure_meaning injects an embedder or cache_dir and reset restores defaults."""
    from mcp_dispatch import Dispatch
    from mcp_dispatch import _skill_meaning as meaning
    from mcp_dispatch.skills import configure_meaning, reset_meaning

    seen: list[list[str]] = []

    def fake_embed(texts: list[str]) -> list[list[float]]:
        seen.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    custom_dir = tmp_path / "custom-cache"
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "env-cache"))
    configure_meaning(cache_dir=custom_dir)
    assert meaning._cache_dir() == custom_dir

    configure_meaning(embedder=fake_embed)
    host = Dispatch(skill_search="meaning")
    host.add("stock", stock)
    assert [s.name for s in host.best_skills("anything")] == ["keep-stock"]
    assert len(seen) == 2

    # Changing cache_dir alone clears the custom embedder and restores lazy loading.
    configure_meaning(cache_dir=tmp_path / "other-cache")
    assert meaning._cache_dir() == tmp_path / "other-cache"
    assert meaning._runtime.embed is None

    reset_meaning()
    assert meaning._cache_dir() == tmp_path / "env-cache"
    assert meaning._runtime.embed is None


def test_dispatch_defaults_to_words_when_fastembed_is_unavailable(stock, monkeypatch):
    """Dispatch gracefully falls back to word search when fastembed is absent."""
    import sys

    from mcp_dispatch import Dispatch
    from mcp_dispatch.skills import configure_meaning, reset_meaning

    monkeypatch.setitem(sys.modules, "fastembed", None)
    host = Dispatch()
    assert host.registry.index.by == "words"
    host.add("stock", stock)
    assert [s.name for s in host.best_skills("delivery")] == ["keep-stock"]

    # Supplying a custom embedder re-enables semantic skill search without fastembed.
    configure_meaning(embedder=lambda texts: [[1.0] for _ in texts])
    try:
        semantic = Dispatch()
        assert semantic.registry.index.by == "meaning"
    finally:
        reset_meaning()


def test_configure_meaning_invalidates_cached_index_vectors_across_dimensions(stock):
    """Switching embedder dimensions via configure_meaning/reset_meaning invalidates cached vectors."""
    from mcp_dispatch import Dispatch
    from mcp_dispatch.skills import configure_meaning, reset_meaning

    configure_meaning(embedder=lambda texts: [[1.0] for _ in texts])
    try:
        host = Dispatch(skill_search="meaning")
        host.add("stock", stock)
        assert [s.name for s in host.best_skills("delivery")] == ["keep-stock"]

        # Switch to a 2-D embedder; cached 1-D vectors must be invalidated cleanly.
        configure_meaning(embedder=lambda texts: [[1.0, 0.0] for _ in texts])
        assert [s.name for s in host.best_skills("delivery")] == ["keep-stock"]

        # Switching again to a 3-D embedder after reset also recomputes vectors cleanly.
        reset_meaning()
        configure_meaning(embedder=lambda texts: [[0.0, 1.0, 0.0] for _ in texts])
        assert [s.name for s in host.best_skills("delivery")] == ["keep-stock"]
    finally:
        reset_meaning()


def test_memory_index_handles_concurrent_generation_change_and_failure_recovery(
    stock, monkeypatch
):
    """Atomic generation snapshots survive mid-search reconfiguration and embedder failure recovery."""
    from mcp_dispatch import Dispatch
    from mcp_dispatch import _skill_meaning as meaning
    from mcp_dispatch.skills import configure_meaning, reset_meaning

    # 1. Reconfigure embedder dimension between generation() and embedded_snapshot().
    configure_meaning(embedder=lambda texts: [[1.0, 0.0] for _ in texts])
    try:
        host = Dispatch(skill_search="meaning")
        host.add("stock", stock)
        assert [s.name for s in host.best_skills("delivery")] == ["keep-stock"]

        orig_snap = meaning.embedded_snapshot
        switched = False

        def racy_snap(texts: list[str], q: str):
            nonlocal switched
            if not switched:
                switched = True
                configure_meaning(embedder=lambda ts: [[1.0, 0.0, 0.0] for _ in ts])
            return orig_snap(texts, q)

        monkeypatch.setattr(meaning, "embedded_snapshot", racy_snap)
        assert [s.name for s in host.best_skills("delivery")] == ["keep-stock"]
        assert switched
    finally:
        reset_meaning()

    # 2. Custom embedder fails on 2nd search; retry loads a different-dimension embedder cleanly.
    calls = 0

    def flaky_2d(texts: list[str]) -> list[list[float]]:
        nonlocal calls
        calls += 1
        if calls > 2:
            raise RuntimeError("embedder crashed")
        return [[1.0, 0.0] for _ in texts]

    configure_meaning(embedder=flaky_2d)
    monkeypatch.setattr(
        meaning, "_load", lambda: lambda ts: [[0.0, 1.0, 0.0] for _ in ts]
    )
    try:
        host2 = Dispatch(skill_search="meaning")
        host2.add("stock", stock)
        assert [s.name for s in host2.best_skills("delivery")] == ["keep-stock"]
        # Triggers failure -> falls back to words and bumps generation.
        host2.best_skills("delivery")
        meaning._runtime.retry_at = 0.0
        # Next search loads 3-D replacement without dimension mismatch against stale 2-D vectors.
        assert [s.name for s in host2.best_skills("delivery")] == ["keep-stock"]
    finally:
        reset_meaning()
