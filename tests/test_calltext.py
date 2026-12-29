"""A call as text: written, read as one call, found inside a longer text."""

from __future__ import annotations

import json
import math
import random
from typing import Any

import pytest

import mcp_dispatch
from mcp_dispatch import calltext, lenient
from mcp_dispatch.calltext import Found, find, parse, render

CALLS = [
    ("get", {"path": "memory/get", "id": "me1"}),
    ("search", {"q": "x", "t": "memory"}),
    ("get", {"calls": [{"path": "a/b"}, {"path": "c/d"}]}),
    ("create", {"path": "shelf/add", "title": "Dune", "tags": ["a", "b"], "n": 3}),
    ("get", {"path": "a/b", "opts": {"deep": {"on": True, "none": None}}}),
    ("get", {"path": "a/b", "text": 'a "quote", a \\ and\na line break {x}'}),
    ("get", {}),
]


def test_the_package_offers_the_module():
    assert mcp_dispatch.calltext is calltext
    assert "calltext" in mcp_dispatch.__all__


# --- render -------------------------------------------------------------------


def test_a_call_is_the_tool_one_space_and_the_arguments_as_one_line_of_json():
    assert render("get", {"path": "memory/get", "id": "me1"}) == (
        'get {"path": "memory/get", "id": "me1"}'
    )
    assert (
        render("search", {"q": "x", "t": "memory"})
        == 'search {"q": "x", "t": "memory"}'
    )
    assert render("get", {}) == "get {}"


def test_the_arguments_are_written_in_the_order_given():
    assert (
        render("get", {"id": "me1", "path": "a/b"})
        == 'get {"id": "me1", "path": "a/b"}'
    )


def test_text_that_is_not_ascii_is_written_as_it_is():
    text = render("search", {"q": "Zürich 北京 ☕"})
    assert text == 'search {"q": "Zürich 北京 ☕"}'
    assert parse(text) == ("search", {"q": "Zürich 北京 ☕"})


def test_a_value_of_none_is_written_as_null_and_a_value_that_is_not_json_is_refused():
    assert (
        render("get", {"path": "a/b", "id": None}) == 'get {"path": "a/b", "id": null}'
    )
    with pytest.raises(TypeError):
        render("get", {"path": "a/b", "id": object()})


# --- parse --------------------------------------------------------------------


@pytest.mark.parametrize(("tool", "arguments"), CALLS)
def test_parse_gives_back_what_render_wrote(tool, arguments):
    assert parse(render(tool, arguments)) == (tool, arguments)


@pytest.mark.parametrize(("tool", "arguments"), CALLS)
def test_a_text_parse_accepts_is_written_again_as_it_was(tool, arguments):
    text = render(tool, arguments)
    assert render(*parse(text)) == text


def test_parse_allows_space_around_the_call():
    assert parse('\n  get {"path": "a/b"}  \n') == ("get", {"path": "a/b"})


@pytest.mark.parametrize(
    "text",
    [
        'get {"path": "a/b"} and then more',
        'get {"path": "a/b"}\nsearch {"q": "x"}',
        'get {"path": "a/b"} {"path": "c/d"}',
        'get {"path": "a/b"}}',
    ],
)
def test_parse_refuses_text_after_the_call_and_says_where(text):
    with pytest.raises(ValueError, match="after the closing brace") as refused:
        parse(text)
    assert "send one call and nothing else" in str(refused.value)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "get",
        'Please get {"path": "a/b"}',
        '`get {"path": "a/b"}`',
        'forget {"path": "a/b"}',
        'get  {"path": "a/b"}',
        'get\n{"path": "a/b"}',
        'Get {"path": "a/b"}',
        'get ["a"]',
    ],
)
def test_parse_refuses_what_is_not_one_call(text):
    with pytest.raises(ValueError, match="is not a call: start with"):
        parse(text)


def test_parse_names_the_tools_it_takes_and_only_those():
    with pytest.raises(ValueError, match="`get` or `create`"):
        parse('read {"path": "a/b"}', ("get", "create"))
    assert parse('read {"path": "a/b"}', ("read",)) == ("read", {"path": "a/b"})
    assert parse('read {"path": "a/b"}', None) == ("read", {"path": "a/b"})
    assert parse('x-y_2 {"a": 1}', None) == ("x-y_2", {"a": 1})


def test_broken_json_is_refused_with_the_place_it_breaks():
    with pytest.raises(ValueError, match=r"is not JSON: .* at `\]\}`"):
        parse('get {"path": "a/b", "id": ]}')
    with pytest.raises(ValueError, match="a comma stands before a closing bracket"):
        parse('get {"path": "a/b",}')
    with pytest.raises(ValueError, match="where the text ends"):
        parse('get {"path": "a/b"')


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_number_that_is_not_json_is_refused(constant):
    with pytest.raises(ValueError, match=f"{constant} is not a JSON value"):
        parse(f'get {{"path": "a/b", "n": {constant}}}')
    with pytest.raises(ValueError, match=f"{constant} is not a JSON value"):
        list(find(f'get {{"path": "a/b", "n": {constant}}}'))


# --- find ---------------------------------------------------------------------


def test_every_call_is_found_with_its_tool_arguments_and_span():
    text = 'First get {"path": "a/b", "q": "x {y}"} and then\ncreate {"path": "a/c"}.'
    found = list(find(text))
    assert found == [
        Found("get", {"path": "a/b", "q": "x {y}"}, 6, 39),
        Found("create", {"path": "a/c"}, 49, 71),
    ]
    assert [text[f.start : f.end] for f in found] == [
        'get {"path": "a/b", "q": "x {y}"}',
        'create {"path": "a/c"}',
    ]


@pytest.mark.parametrize(("tool", "arguments"), CALLS)
def test_the_span_of_a_call_is_exactly_what_render_wrote(tool, arguments):
    call = render(tool, arguments)
    text = f"Run {call}, then stop. É {call}"
    found = list(find(text))
    assert [(f.tool, f.arguments) for f in found] == [(tool, arguments)] * 2
    assert [text[f.start : f.end] for f in found] == [call, call]


def test_a_call_with_non_ascii_text_has_a_span_in_characters():
    text = 'Zürich ☕ search {"q": "北京"} ☕ get {"path": "a/b"}'
    spans = [text[f.start : f.end] for f in find(text)]
    assert spans == ['search {"q": "北京"}', 'get {"path": "a/b"}']


def test_a_batch_of_calls_is_one_call_with_the_list_as_its_argument():
    text = 'get {"calls": [{"path": "a/b"}, {"path": "c/d"}]} done'
    (found,) = find(text)
    assert found.arguments == {"calls": [{"path": "a/b"}, {"path": "c/d"}]}
    assert (
        text[found.start : found.end]
        == 'get {"calls": [{"path": "a/b"}, {"path": "c/d"}]}'
    )


def test_a_call_in_prose_is_found():
    text = 'To read it, send get {"path": "memory/get", "id": "me1"}. Then wait.'
    assert [(f.tool, f.arguments) for f in find(text)] == [
        ("get", {"path": "memory/get", "id": "me1"})
    ]


def test_a_call_in_a_fenced_block_is_found_with_its_span_in_the_whole_text():
    text = 'Send:\n\n```\nget {"path": "a/b"}\nsearch {"q": "x"}\n```\n\nand `get {"path": "c/d"}`.\n'
    found = list(find(text))
    assert [f.tool for f in found] == ["get", "search", "get"]
    assert [text[f.start : f.end] for f in found] == [
        'get {"path": "a/b"}',
        'search {"q": "x"}',
        'get {"path": "c/d"}',
    ]


def test_two_calls_on_one_line_are_two_calls():
    text = 'get {"path": "a/b"} search {"q": "x"}'
    assert [(f.tool, f.start, f.end) for f in find(text)] == [
        ("get", 0, 19),
        ("search", 20, 37),
    ]


@pytest.mark.parametrize(
    "text",
    [
        'forget {"path": "a/b"}',
        'budget {"q": "x"}',
        'get2 {"path": "a/b"}',
        '_get {"path": "a/b"}',
        'shelf/get {"path": "a/b"}',
        'shelf.get {"path": "a/b"}',
        'read-get {"path": "a/b"}',
        'get {"path": "a/b"}'.replace("get", "get-all"),
    ],
)
def test_a_tools_name_at_the_end_of_a_longer_word_is_not_a_call(text):
    assert list(find(text)) == []


def test_a_name_must_be_followed_by_one_space_and_a_brace():
    assert list(find('get{"path": "a/b"} get  {"q": 1} get\n{"q": 1} get ')) == []
    assert [f.tool for f in find('(get {"path": "a/b"}) "search {}"')] == [
        "get",
        "search",
    ]


def test_only_the_tools_asked_for_are_looked_for():
    text = 'get {"path": "a/b"} read {"path": "c/d"}'
    assert [f.tool for f in find(text)] == ["get"]
    assert [f.tool for f in find(text, ("read",))] == ["read"]
    assert [f.tool for f in find(text, ("get", "read"))] == ["get", "read"]
    assert [f.tool for f in find(text, None)] == ["get", "read"]
    assert list(find(text, ())) == []


def test_text_inside_a_call_that_was_found_is_not_searched_again():
    text = 'create {"path": "a/b", "text": "then get {\\"path\\": \\"c/d\\"}"} get {"path": "e/f"}'
    assert [f.tool for f in find(text)] == ["create", "get"]


def test_a_call_that_is_not_json_raises_with_the_place_and_the_calls_before_it_are_found():
    text = 'get {"path": "a/b"} and get {"path": "c/d", "id": ]}'
    found = find(text)
    assert next(found).tool == "get"
    with pytest.raises(
        ValueError, match=r"the call `get \{.*` is not JSON: .* at `\]\}`"
    ):
        next(found)


def test_skip_broken_leaves_out_a_call_that_cannot_be_read_and_finds_the_rest():
    text = (
        'get {"path": "a/b",} then get {"n": NaN} then search {"q": "x"}'
        ' and get {"path": "c/d"'
    )
    assert [(f.tool, f.arguments) for f in find(text, skip_broken=True)] == [
        ("search", {"q": "x"})
    ]
    text = 'get {"path": "a/b",} get {"path": "c/d"}'
    (found,) = find(text, skip_broken=True)
    assert text[found.start : found.end] == 'get {"path": "c/d"}'


def test_a_text_without_a_call_has_none():
    assert list(find("")) == []
    assert list(find("No call here, only {braces} and get.")) == []


def test_render_writes_a_nan_it_was_given_and_parse_refuses_it() -> None:
    """A refusal quotes the arguments a caller sent, so ``render`` does not
    fail over one that is not JSON; the text is then not a call to read."""
    shown = render("search", {"q": "x", "n": float("nan")})
    assert shown == 'search {"q": "x", "n": NaN}'
    with pytest.raises(ValueError, match="NaN is not a JSON value"):
        parse(shown)


def test_calltext_rejects_deeply_nested_json_without_recursion_error() -> None:
    """Deeply nested JSON objects raise ValueError and are skipped by skip_broken."""
    deep = "get " + '{"a":' * 10_000 + "1" + "}" * 10_000
    with pytest.raises(ValueError, match="nesting is too deep"):
        parse(deep)
    assert list(find(deep + ' get {"path": "a/b"}', skip_broken=True)) == [
        Found("get", {"path": "a/b"}, len(deep) + 1, len(deep) + 20)
    ]


# --- lenient hardening regressions --------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        '{"x": NaN}',
        '{"x": Infinity}',
        '{"x": -Infinity}',
        "{x: NaN}",
        "{x: Infinity}",
        "[1, -Infinity]",
        "NaN",
        "Infinity",
        "-Infinity",
        "1e500",
        "[1e500]",
        "{a: 1e500}",
    ],
)
def test_lenient_rejects_non_finite_constants_and_overflow(text: str) -> None:
    """NaN, Infinity, -Infinity and float overflow raise ValueError, never non-finite floats."""
    with pytest.raises(ValueError) as caught:
        lenient.loads(text)
    assert type(caught.value) is ValueError
    assert "at character" in str(caught.value)
    # Quoted names remain ordinary JSON strings.
    assert lenient.loads('{"x": "NaN", "y": "-Infinity"}') == (
        {"x": "NaN", "y": "-Infinity"},
        (),
    )


@pytest.mark.parametrize("text", ["[01]", "01", "[-00]", "{a: 01}"])
def test_lenient_leading_zero_numbers_raise_clean_parse_error(text: str) -> None:
    """Leading-zero numbers raise lenient ValueError, never raw JSONDecodeError."""
    with pytest.raises(ValueError, match=r"invalid number .* at character") as caught:
        lenient.loads(text)
    assert not isinstance(caught.value, json.JSONDecodeError)


def test_lenient_decodes_utf16_surrogate_pairs_in_repaired_strings() -> None:
    """Valid UTF-16 surrogate pairs in repaired strings decode to valid Unicode."""
    value, repairs = lenient.loads(r"['\uD83D\uDE00', '\uD83D\uDE80']")
    assert value == ["😀", "🚀"]
    assert repairs == ("single quotes",)
    assert value[0].encode("utf-8") == "😀".encode()
    # High surrogate followed by non-surrogate or end-of-string does not crash.
    lone, _ = lenient.loads(r"['\uD83D\u0041', '\uD83D']")
    assert lone == ["\ud83dA", "\ud83d"]
    # Invalid \u escape fails cleanly.
    with pytest.raises(ValueError, match=r"\\u escape needs four hex digits"):
        lenient.loads(r"['\u12']")


@pytest.mark.parametrize(
    "text",
    [
        "[" * 10_000 + "]" * 10_000,
        "[" * 200,
        '{"a":' * 10_000 + "1" + "}" * 10_000,
        '{"a":' * 200,
    ],
)
def test_lenient_rejects_deep_nesting_without_recursion_error(text: str) -> None:
    """Deep nesting raises a bounded ValueError rather than RecursionError."""
    with pytest.raises(ValueError, match="nesting is too deep at character") as caught:
        lenient.loads(text)
    assert type(caught.value) is ValueError


def test_lenient_handles_trailing_comma_at_eof_and_unquoted_date_rejection() -> None:
    """Trailing commas at EOF report both repairs and digit-prefixed tokens fail cleanly."""
    assert lenient.loads("[1, ") == (
        [1],
        ("a trailing comma", "missing closing `]`"),
    )
    assert lenient.loads("{a: 1, ") == (
        {"a": 1},
        ("unquoted key `a`", "a trailing comma", "missing closing `}`"),
    )
    with pytest.raises(ValueError, match="at character") as caught:
        lenient.loads("{id: 2026-01-01}")
    assert type(caught.value) is ValueError


# --- deterministic seeded property & fuzz suites ------------------------------


def _rand_json(rng: random.Random, depth: int = 0) -> Any:
    if depth >= 3:
        kind = rng.randint(0, 4)
    else:
        kind = rng.randint(0, 6)
    if kind == 0:
        return None
    if kind == 1:
        return rng.choice((True, False))
    if kind == 2:
        return rng.randint(-10_000, 10_000)
    if kind == 3:
        return round(rng.uniform(-1000.0, 1000.0), 4)
    if kind == 4:
        chars = "ab12 \"'\\/\n\t{}[]é界😀"
        return "".join(rng.choice(chars) for _ in range(rng.randint(0, 10)))
    if kind == 5:
        return [_rand_json(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    return {f"k{i}": _rand_json(rng, depth + 1) for i in range(rng.randint(0, 4))}


def _all_finite(value: Any) -> bool:
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_all_finite(item) for item in value)
    if isinstance(value, dict):
        return all(_all_finite(v) for v in value.values())
    return True


def test_seeded_valid_json_parses_without_repairs_in_lenient() -> None:
    """Deterministic property test: every valid JSON value parses cleanly with no repairs."""
    rng = random.Random(20261231)
    for _ in range(250):
        value = _rand_json(rng)
        for ensure_ascii in (False, True):
            raw = json.dumps(value, ensure_ascii=ensure_ascii)
            parsed, repairs = lenient.loads(raw)
            assert parsed == value
            assert repairs == ()


def test_seeded_malformed_inputs_never_crash_lenient() -> None:
    """Deterministic fuzz test: mutated inputs never leak JSONDecodeError or RecursionError."""
    rng = random.Random(20270101)
    tokens = [
        "{",
        "}",
        "[",
        "]",
        ":",
        "=",
        ",",
        '"',
        "'",
        " ",
        "\n",
        "\r",
        "\t",
        "\x00",
        "a",
        "key",
        "0",
        "01",
        "-00",
        "1e500",
        "True",
        "False",
        "None",
        "true",
        "null",
        "NaN",
        "Infinity",
        "-Infinity",
        r"\n",
        r"\x",
        r"\uD83D\uDE00",
        r"\u12",
        "\\",
    ]
    for _ in range(400):
        sample = "".join(rng.choice(tokens) for _ in range(rng.randint(0, 30)))
        try:
            value, repairs = lenient.loads(sample)
        except ValueError as exc:
            assert type(exc) is ValueError, type(exc)
            assert "at character" in str(exc)
        else:
            assert isinstance(repairs, tuple)
            assert _all_finite(value)


def test_seeded_calltext_roundtrip_and_fuzz() -> None:
    """Deterministic property & fuzz test for calltext.render, parse and find."""
    rng = random.Random(20270102)
    tools = ("get", "create", "destroy", "share", "search")
    for _ in range(150):
        count = rng.randint(1, 3)
        expected: list[tuple[str, dict[str, Any]]] = []
        chunks: list[str] = []
        for _ in range(count):
            tool = rng.choice(tools)
            args = {f"p{i}": _rand_json(rng, depth=1) for i in range(rng.randint(0, 4))}
            rendered = render(tool, args)
            assert parse(rendered, tools) == (tool, args)
            expected.append((tool, args))
            chunks.append(rng.choice(("See ", "Zürich ☕ ", "\n```\n", "(")))
            chunks.append(rendered)
            chunks.append(rng.choice((".", "\n```\n", ") ", "\n")))
        text = "".join(chunks)
        found = list(find(text, tools))
        assert [(f.tool, f.arguments) for f in found] == expected
        assert [text[f.start : f.end] for f in found] == [
            render(t, a) for t, a in expected
        ]
    # Fuzz find(skip_broken=True) and parse on noisy strings.
    noise = [
        "get ",
        "search ",
        "forget ",
        "{",
        "}",
        '"a":',
        "NaN",
        "Infinity",
        "1,",
        "\\n",
        "\n",
        "x ",
        "[]",
    ]
    for _ in range(200):
        raw = "".join(rng.choice(noise) for _ in range(rng.randint(0, 35)))
        for hit in find(raw, tools, skip_broken=True):
            assert parse(raw[hit.start : hit.end], tools) == (hit.tool, hit.arguments)
        try:
            tool, args = parse(raw, tools)
        except ValueError as exc:
            assert type(exc) is ValueError
        else:
            assert tool in tools and isinstance(args, dict)


def test_calltext_rejects_overflow_float_and_lenient_enforces_fast_path_depth() -> None:
    """calltext rejects overflowing floats; lenient enforces _MAX_DEPTH on strict JSON fast path."""
    from mcp_dispatch import lenient

    with pytest.raises(ValueError, match="out of range"):
        parse('get {"path": "a/b", "x": 1e500}', ("get",))

    ok_depth, repairs = lenient.loads("[" * 128 + "]" * 128)
    assert isinstance(ok_depth, list) and repairs == ()

    with pytest.raises(ValueError, match="nesting is too deep"):
        lenient.loads("[" * 129 + "]" * 129)
