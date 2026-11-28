"""Skill files: the header, the index made from the headers, the ranking."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_dispatch.skills import (
    STANDARD_NAMES,
    Skill,
    example_calls,
    files,
    index_text,
    line,
    load_index,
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
    assert skill.entry() == {
        "title": "Lend a book",
        "summary": "record who borrowed a book and get it back",
        "answers": answers,
        "uses": [],
    }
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
            "shelf: skills/lend-a-book.md: the example after 'create' is not JSON:"
            f" {call!r}"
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
    assert len(problems) == 2
    assert problems[0].endswith(ANSWERS) and "is not JSON" in problems[1]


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
    said = f'"calls" in an example is a list of one or more calls: {shown}'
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
    (tmp_path / "index.json").write_text("{}", encoding="utf-8")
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


# --- the index ------------------------------------------------------------------


def shelf_of_skills(directory: Path) -> list[Skill]:
    write_skill(
        directory,
        "return-a-book",
        title="Return a book",
        summary="zurück ins Regal",
        answers=["how do I take a book back?", "is it back?"],
        body='create {"path": "shelf/return", "book": "b1"}',
    )
    write_skill(directory, "lend-a-book", body='search {"q": "dune", "t": "book"}')
    found, problems = scan("shelf", directory, STANDARD_NAMES)
    assert problems == []
    return found


def test_the_index_is_the_headers_as_json_in_the_order_of_the_names(tmp_path):
    found = shelf_of_skills(tmp_path)
    text = index_text(reversed(found))
    assert json.loads(text) == {
        "skills": {
            "lend-a-book": {
                "title": "Lend a book",
                "summary": "record who borrowed a book and get it back",
                "answers": ["how do I lend a book to someone?"],
                "uses": ["search"],
            },
            "return-a-book": {
                "title": "Return a book",
                "summary": "zurück ins Regal",
                "answers": ["how do I take a book back?", "is it back?"],
                "uses": ["shelf/return"],
            },
        }
    }
    assert list(json.loads(text)["skills"]) == ["lend-a-book", "return-a-book"]
    # a file a person can read and a diff can show
    assert text.startswith('{\n "skills": {\n  "lend-a-book": {\n')
    assert "zurück" in text and text.endswith("}\n")
    assert index_text([]) == '{\n "skills": {}\n}\n'


def test_the_index_gives_the_skills_back_and_reads_no_skill_file(tmp_path):
    found = shelf_of_skills(tmp_path)
    (tmp_path / "index.json").write_text(index_text(found), encoding="utf-8")
    for file in files(tmp_path):
        file.write_text("no header any more", encoding="utf-8")
    assert load_index("shelf", tmp_path) == found


def test_a_skill_whose_name_begins_another_ones_keeps_the_index_current(tmp_path):
    # `lend-a-book.md` sorts before `lend.md` as a file and after it as a name
    for name in ("lend", "lend-a-book", "lend_twice", "lend2"):
        write_skill(tmp_path, name)
    found, _ = scan("shelf", tmp_path, STANDARD_NAMES)
    (tmp_path / "index.json").write_text(index_text(found), encoding="utf-8")
    loaded = load_index("shelf", tmp_path)
    assert sorted(skill.name for skill in loaded) == [
        "lend",
        "lend-a-book",
        "lend2",
        "lend_twice",
    ]


def test_the_files_and_the_index_list_the_skills_in_the_order_of_their_names(tmp_path):
    for name in ("lend_twice", "lend2", "lend-a-book", "lend"):
        write_skill(tmp_path, name)
    names = ["lend", "lend-a-book", "lend2", "lend_twice"]
    # by the skills' names, which is not how the files' names sort
    assert [file.name for file in files(tmp_path)] == [f"{name}.md" for name in names]
    assert sorted(file.name for file in files(tmp_path))[:2] == [
        "lend-a-book.md",
        "lend.md",
    ]
    found, problems = scan("shelf", tmp_path, STANDARD_NAMES)
    assert problems == [] and [skill.name for skill in found] == names
    (tmp_path / "index.json").write_text(index_text(found), encoding="utf-8")
    assert load_index("shelf", tmp_path) == found


def test_a_directory_without_an_index_has_no_skills_unless_it_has_skill_files(tmp_path):
    assert load_index("shelf", tmp_path) == []
    (tmp_path / "notes.txt").write_text("not a skill", encoding="utf-8")
    assert load_index("shelf", tmp_path) == []
    write_skill(tmp_path, "lend-a-book")
    with pytest.raises(ValueError) as caught:
        load_index("shelf", tmp_path)
    assert str(caught.value) == (
        f"package 'shelf': {tmp_path / 'index.json'} is missing;"
        " run `mcp-dispatch update`"
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{not json",
        "[]",
        "{}",
        '{"skills": []}',
        '{"skills": {"lend-a-book": "Lend a book"}}',
        '{"skills": {"lend-a-book": {"title": "Lend a book", "summary": "s"}}}',
        '{"skills": {"lend-a-book": {"title": "t", "summary": "s", "answers": 1,'
        ' "uses": []}}}',
    ],
)
def test_an_index_that_cannot_be_read_is_refused(tmp_path, text):
    write_skill(tmp_path, "lend-a-book")
    index = tmp_path / "index.json"
    index.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError) as caught:
        load_index("shelf", tmp_path)
    message = str(caught.value)
    assert message.startswith(f"package 'shelf': {index} cannot be read (")
    assert message.endswith("); run `mcp-dispatch update`")


def test_an_index_that_lists_other_files_than_there_are_is_refused(tmp_path):
    found = shelf_of_skills(tmp_path)
    index = tmp_path / "index.json"
    index.write_text(index_text(found), encoding="utf-8")

    def refusal() -> str:
        with pytest.raises(ValueError) as caught:
            load_index("shelf", tmp_path)
        said = str(caught.value)
        assert said.startswith(f"package 'shelf': {index} is out of date (")
        assert said.endswith("); run `mcp-dispatch update`")
        return said.split("(")[1].split(")")[0]

    write_skill(tmp_path, "sell-a-book")
    write_skill(tmp_path, "buy-a-book")
    assert refusal() == "not in it: buy-a-book, sell-a-book"
    (tmp_path / "lend-a-book.md").unlink()
    assert refusal() == (
        "not in it: buy-a-book, sell-a-book; no such file: lend-a-book"
    )
    (tmp_path / "sell-a-book.md").unlink()
    (tmp_path / "buy-a-book.md").unlink()
    assert refusal() == "no such file: lend-a-book"
    # with the files it lists it is taken, whatever their headers say by now
    write_skill(tmp_path, "lend-a-book", title="Lend two books")
    assert [skill.title for skill in load_index("shelf", tmp_path)] == [
        "Lend a book",
        "Return a book",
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
