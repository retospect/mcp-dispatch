"""Unit tests for :mod:`mcp_dispatch.toon`."""

from __future__ import annotations

import math
import random
from collections.abc import Iterator, Sequence
from pathlib import PurePosixPath
from typing import Any, cast

import pytest

import mcp_dispatch
from mcp_dispatch import toon
from mcp_dispatch.toon import dump, encode_cell, escape_cell, load, unescape_cell

#: Tab plus every line break ``str.splitlines`` honours.
BREAKERS = {
    "tab": "\t",
    "newline": "\n",
    "carriage return": "\r",
    "vertical tab": "\v",
    "form feed": "\f",
    "file separator": "\x1c",
    "group separator": "\x1d",
    "record separator": "\x1e",
    "next line": "\x85",
    "line separator": "\u2028",
    "paragraph separator": "\u2029",
}
_SCHEMA = ["id", "title", "n"]
breaker = pytest.mark.parametrize("ch", BREAKERS.values(), ids=BREAKERS.keys())


def _rows(ch: str) -> list[dict[str, object]]:
    return [
        {"id": "r1", "title": f"first{ch}second", "n": 3},
        {"id": "r2", "title": "plain", "n": 4},
    ]


def _stringify(rows: list[dict[str, object]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    keys: list[str] = []
    for row in rows:
        for k in row:
            if k not in keys:
                keys.append(k)
    for row in rows:
        new: dict[str, str] = {}
        for k in keys:
            v = row.get(k)
            if v is None:
                new[k] = ""
            elif v is True:
                new[k] = "true"
            elif v is False:
                new[k] = "false"
            elif isinstance(v, float):
                new[k] = repr(v)
            else:
                new[k] = str(v)
        out.append(new)
    return out


def test_the_package_offers_the_module() -> None:
    """Top-level package exports toon and toon exports encode_cell."""
    assert mcp_dispatch.toon is toon
    assert "toon" in mcp_dispatch.__all__
    assert "encode_cell" in toon.__all__
    assert toon.encode_cell is encode_cell


# --- dump ---------------------------------------------------------------------


def test_empty_list_renders_empty_string() -> None:
    """Dumping an empty list with no schema returns an empty string."""
    assert dump([]) == ""


def test_empty_list_with_explicit_schema_renders_header_only() -> None:
    """Dumping an empty list with a pinned schema still emits the braced header."""
    assert dump([], schema=["a", "b"]) == "{a\tb}"


def test_single_and_multiple_rows_emit_braced_header_without_trailing_newline() -> None:
    """Rows emit under a braced tab-separated header with no trailing newline."""
    assert dump([{"a": "1", "b": "2"}]) == "{a\tb}\n1\t2"
    assert (
        dump([{"a": "1", "b": "2"}, {"a": "3", "b": "4"}, {"a": "5", "b": "6"}])
        == "{a\tb}\n1\t2\n3\t4\n5\t6"
    )
    assert dump({"x": "1", "y": "2"}) == "{x\ty}\n1\t2"
    assert not dump([{"a": "1"}]).endswith("\n")


def test_column_ordering_and_schema_projection() -> None:
    """Default column order unions keys in first-seen order; schema projects and pads."""
    out = dump([{"z": "1", "a": "2"}, {"a": "3", "z": "4", "m": "5"}])
    header = out.splitlines()[0]
    assert header == "{z\ta\tm}"
    assert dump([{"b": "2", "a": "1", "c": "3"}], schema=["a", "b", "c"]) == (
        "{a\tb\tc}\n1\t2\t3"
    )
    projected = dump([{"a": "1", "b": "2", "secret": "shh"}], schema=["a", "b"])
    assert "secret" not in projected and "shh" not in projected
    assert dump([{"a": "1"}], schema=["a", "b"]) == "{a\tb}\n1\t"


def test_scalar_encoding_and_duck_typed_numpy_scalars() -> None:
    """Scalars encode cleanly, including duck-typed numpy scalars via .item()."""
    assert dump([{"a": None, "b": "x"}]) == "{a\tb}\n\tx"
    assert dump([{"a": True, "b": False}]) == "{a\tb}\ntrue\tfalse"
    assert dump([{"a": 42, "b": -7}]) == "{a\tb}\n42\t-7"
    assert dump([{"a": 1.0}]) == "{a}\n1.0"
    assert dump([{"a": math.pi}]).endswith(repr(math.pi))
    path = PurePosixPath("/tmp/x")
    assert dump([{"a": path}]) == f"{{a}}\n{path!s}"

    class _FakeNumpyScalar:
        __module__ = "numpy"

        def __init__(self, inner: object) -> None:
            self._inner = inner

        def item(self) -> object:
            return self._inner

        def __repr__(self) -> str:
            return f"np.scalar({self._inner!r})"

    out = dump(
        [
            {
                "f": _FakeNumpyScalar(0.2),
                "i": _FakeNumpyScalar(3),
                "b": _FakeNumpyScalar(True),
            }
        ]
    )
    assert out == "{f\ti\tb}\n0.2\t3\ttrue"


def test_escape_and_quoting_rules_for_dump() -> None:
    """Breakers escape visibly, mid-cell quotes stay bare, leading quotes and sep wrap."""
    assert dump([{"a": "ab\tcd"}]) == "{a}\nab\\tcd"
    assert dump([{"a": "line1\nline2"}]) == "{a}\nline1\\nline2"
    assert dump([{"a": "x\ry"}]) == "{a}\nx\\ry"
    assert dump([{"a": 'he said "hi"'}]) == '{a}\nhe said "hi"'
    assert dump([{"a": '"already-quoted"'}]) == '{a}\n"""already-quoted"""'
    assert load(dump([{"a": '"already-quoted"'}])) == [{"a": '"already-quoted"'}]
    assert dump([{"a": 'he said "hi"\nthen left'}]) == '{a}\nhe said "hi"\\nthen left'
    assert dump([{"a": "hello world"}]) == "{a}\nhello world"
    assert dump([{"weird\tkey": "v"}]) == "{weird\\tkey}\nv"
    assert dump([{"a": "1", "b": "2"}], sep=",") == "{a,b}\n1,2"
    assert dump([{"a": "x,y", "b": "x\ty"}], sep=",") == '{a,b}\n"x,y",x\\ty'
    assert dump([{"a": 'he said "hi",\nthen left'}], sep=",") == (
        '{a}\n"he said ""hi"",\\nthen left"'
    )


def test_encode_cell_without_escape_quotes_raw_breakers() -> None:
    """Opting out of escaping preserves backslashes and wraps raw breakers in quotes."""
    assert encode_cell(r"\nu", escape=False) == r"\nu"
    assert encode_cell("a\nb", "\t", escape=False) == '"a\nb"'
    assert encode_cell('a\t"b"', "\t", escape=False) == '"a\t""b"""'
    assert encode_cell('"lead') == '"""lead"'


def test_dump_accepts_sequences_and_rejects_invalid_inputs() -> None:
    """dump accepts tuples and custom Sequences while rejecting strings, bytes and bad rows."""

    class RowSeq(Sequence[dict[str, str]]):
        def __init__(self, items: list[dict[str, str]]) -> None:
            self._items = items

        def __getitem__(self, index: Any) -> Any:
            return self._items[index]

        def __len__(self) -> int:
            return len(self._items)

        def __iter__(self) -> Iterator[dict[str, str]]:
            return iter(self._items)

    assert dump(({"a": "1", "b": "2"}, {"a": "3", "b": "4"})) == "{a\tb}\n1\t2\n3\t4"
    assert dump(RowSeq([{"a": "1"}])) == "{a}\n1"
    assert dump([{}]) == ""
    for bad in ("not a row", b"bytes", bytearray(b"ba"), [1, 2, 3], (1,)):
        with pytest.raises(TypeError):
            dump(cast(Any, bad))


@pytest.mark.parametrize("bad_sep", ["", "\n", "\r", "\r\n", '"', ',"'])
def test_invalid_separator_is_rejected(bad_sep: str) -> None:
    """Empty, line-breaking or quote-containing separators raise ValueError."""
    with pytest.raises(ValueError, match="sep"):
        dump([{"a": "1"}], sep=bad_sep)
    with pytest.raises(ValueError, match="sep"):
        load("{a}\n1", sep=bad_sep)
    with pytest.raises(ValueError, match="sep"):
        encode_cell("1", bad_sep)


# --- load ---------------------------------------------------------------------


def test_load_empty_whitespace_and_header_only_documents() -> None:
    """Empty, whitespace-only, and header-only documents return an empty list."""
    assert load("") == []
    assert load("   \n  \n") == []
    assert load("a\tb") == []
    assert load("{a\tb}") == []


def test_load_parses_rows_as_strings_and_handles_short_rows() -> None:
    """load returns string-valued dicts and pads short rows with empty strings."""
    assert load("a\tb\n1\t2") == [{"a": "1", "b": "2"}]
    assert load("a\tb\n1\t2\n3\t4\n5\t6") == [
        {"a": "1", "b": "2"},
        {"a": "3", "b": "4"},
        {"a": "5", "b": "6"},
    ]
    out = load("n\n42")
    assert out == [{"n": "42"}] and isinstance(out[0]["n"], str)
    assert load("a\tb\n\tx") == [{"a": "", "b": "x"}]
    assert load("a\tb\n1") == [{"a": "1", "b": ""}]


def test_load_respects_rfc4180_quoting_and_line_endings() -> None:
    """load unquotes separators, newlines, doubled quotes, CRLF, and trailing blanks."""
    assert load('a\tb\n"x\ty"\tz') == [{"a": "x\ty", "b": "z"}]
    assert load('a\n"line1\nline2"') == [{"a": "line1\nline2"}]
    assert load('a\n"he said ""hi"""') == [{"a": 'he said "hi"'}]
    assert load('a\tb\n""\tx') == [{"a": "", "b": "x"}]
    assert load("a\tb\n1\t2\n") == [{"a": "1", "b": "2"}]
    assert load("a\tb\n1\t2\n\n\n") == [{"a": "1", "b": "2"}]
    assert load("a\tb\r\n1\t2\r\n") == [{"a": "1", "b": "2"}]
    assert load("a\tb\r1\t2\r") == [{"a": "1", "b": "2"}]
    assert load('"weird\tkey"\tb\nv\tw') == [{"weird\tkey": "v", "b": "w"}]
    assert load("a,b\n1,2", sep=",") == [{"a": "1", "b": "2"}]
    assert load('a,b\n"x,y",z', sep=",") == [{"a": "x,y", "b": "z"}]
    # Unterminated quote at EOF flushes cleanly rather than looping.
    assert load('a\n"unterminated') == [{"a": "unterminated"}]


# --- roundtrip & cell breakers ------------------------------------------------


@pytest.mark.parametrize(
    "rows",
    [
        [{"a": "1", "b": "2"}],
        [{"a": "x", "b": "y"}, {"a": "z", "b": "w"}],
        [{"a": "with\tseparator"}],
        [{"a": "with\nnewline"}],
        [{"a": 'with "quote"'}],
        [{"a": "x\ry"}],
        [{"a": None, "b": "x"}],
        [{"a": True, "b": False}],
        [{"a": 42, "b": -7}],
        [{"a": 1.5, "b": 0.0}],
        [{"a": "", "b": ""}],
        [{"a": "tab\there\tand\there"}],
        [{"a": 'quote " then \ttab'}],
    ],
)
def test_roundtrip_preserves_string_form(rows: list[dict[str, object]]) -> None:
    """load(dump(rows)) reproduces the stringified form of well-behaved rows."""
    assert load(dump(rows)) == _stringify(rows)


def test_roundtrip_with_schema_and_separator() -> None:
    """Pinned schema, missing keys, and comma separator survive roundtrip."""
    rows = [{"a": "1", "b": "2"}, {"a": "3", "b": "4"}]
    assert load(dump(rows, schema=["b", "a"])) == [
        {"b": "2", "a": "1"},
        {"b": "4", "a": "3"},
    ]
    assert load(dump([{"a": "1"}, {"a": "3", "b": "4"}], schema=["a", "b"])) == [
        {"a": "1", "b": ""},
        {"a": "3", "b": "4"},
    ]
    csv_rows = [{"a": "1", "b": "2"}, {"a": "with,comma", "b": "y"}]
    assert load(dump(csv_rows, sep=","), sep=",") == csv_rows


@pytest.mark.parametrize(
    "cell",
    [
        "tab\there",
        "newline\nhere",
        'quote " here',
        "all\tof\nthe\rabove",
        " ",
        "\t",
        "\n",
    ],
)
def test_single_cell_survives_roundtrip(cell: str) -> None:
    """Single-cell values with embedded whitespace or mid-cell quotes roundtrip."""
    assert load(dump([{"a": cell}])) == [{"a": cell}]


@breaker
def test_toon_row_and_column_count_unchanged(ch: str) -> None:
    """No line- or column-breaking character splits a data row or adds a column."""
    out = dump(_rows(ch), schema=_SCHEMA)
    lines = out.splitlines()
    assert len(lines) == 3
    assert [len(line.split("\t")) for line in lines] == [3, 3, 3]
    if ch not in "\t\n":
        assert ch not in out


@breaker
def test_toon_header_cell_cannot_break_the_header(ch: str) -> None:
    """No line- or column-breaking character in a header key splits the header."""
    out = dump([{f"first{ch}second": "v", "b": "w"}])
    lines = out.splitlines()
    assert len(lines) == 2
    assert [len(line.split("\t")) for line in lines] == [2, 2]


@breaker
def test_load_and_unescape_reverse_every_breaker(ch: str) -> None:
    """load and unescape_cell reverse every breaker escaped by escape_cell."""
    rows = _rows(ch)
    decoded = load(dump(rows, schema=_SCHEMA))
    assert [r["title"] for r in decoded] == [r["title"] for r in rows]
    sample = f"a{ch}b"
    assert unescape_cell(escape_cell(sample)) == sample


def test_escapes_are_visible_and_non_tab_sep_quotes_and_escapes() -> None:
    """Escapes render as visible sequences and non-tab separators also quote."""
    assert (
        dump([{"a": "x\ty\nz\r\v\f\x85\u2028\u2029"}])
        == "{a}\nx\\ty\\nz\\r\\v\\f\\u0085\\u2028\\u2029"
    )
    out = dump([{"a": "x,y\nz", "b": "w"}], sep=",")
    assert out == '{a,b}\n"x,y\\nz",w'
    assert load(out, sep=",") == [{"a": "x,y\nz", "b": "w"}]


@pytest.mark.parametrize(
    "cell",
    [
        r"\alpha",
        r"\nu",
        r"C:\temp",
        'create {"path": "memory/put", "text": "a\\nb"}',
        "trailing\\",
    ],
)
def test_cell_without_a_breaker_is_emitted_unchanged(cell: str) -> None:
    """Backslashes are not doubled so call recipes and LaTeX emit verbatim."""
    assert dump([{"a": cell}]) == "{a}\n" + cell


# --- codec hardening regressions & seeded property/fuzz tests -----------------


@pytest.mark.parametrize(
    "rows",
    [
        [{"a": '"hello" world'}],
        [{"a": '"oops', "b": "ok"}],
        [{"a": '"', "b": '""'}, {"a": '"""', "b": 'mid"quote'}],
        [{"a": '"\n"'}],
        [{"a": ""}],
        [{"a": None}],
        [{"a": ""}, {"a": "x"}],
        [{"a": "x"}, {"a": ""}],
        [{"a": ""}, {"a": ""}],
        [{"": "1"}],
        [{"": ""}],
        [{"{a}": "1", "b}": "2"}],
    ],
)
def test_leading_quotes_single_empty_rows_and_braced_headers_roundtrip(
    rows: list[dict[str, object]],
) -> None:
    """Leading quotes, 1-column empty rows, empty headers and braced keys round-trip."""
    dumped = dump(rows)
    expected = _stringify(rows)
    assert load(dumped) == expected
    assert load(dumped + "\n") == expected
    assert load("\n" + dumped + "\r\n") == expected


@pytest.mark.parametrize("sep", [",", "|", " | ", "::"])
def test_non_tab_separator_in_headers_and_cells_roundtrips(sep: str) -> None:
    """Headers and cells containing a custom separator survive braced header parsing."""
    rows = [
        {f"a{sep}b": f'"{sep}v1', "c": f"x{sep}y", f"d{sep}e": ""},
        {f"a{sep}b": "", "c": '"', f"d{sep}e": f"{{z{sep}w}}"},
    ]
    dumped = dump(rows, sep=sep)
    assert load(dumped, sep=sep) == rows


def test_empty_braced_header_returns_empty_list() -> None:
    """A bare empty braced header or header with trailing newline yields no rows."""
    assert load("{}\n1") == []
    assert load("{a}\n") == []


def _rand_text(rng: random.Random, *, sep: str) -> str:
    alphabet = [
        "a",
        "b",
        "1",
        " ",
        '"',
        "'",
        "{",
        "}",
        ",",
        "|",
        ";",
        "\t",
        "\n",
        "\r",
        "\v",
        "\f",
        "\x85",
        "\u2028",
        "\u2029",
        "é",
        "界",
        "😀",
        sep,
    ]
    length = rng.randint(0, 12)
    return "".join(rng.choice(alphabet) for _ in range(length))


def test_seeded_random_tables_roundtrip_losslessly() -> None:
    """Deterministic property test: random TOON tables round-trip across separators."""
    rng = random.Random(20261229)
    separators = ("\t", ",", "|", ";", " | ")
    for _ in range(180):
        sep = rng.choice(separators)
        ncols = rng.randint(1, 6)
        cols: list[str] = []
        while len(cols) < ncols:
            name = _rand_text(rng, sep=sep)
            if name not in cols:
                cols.append(name)
        nrows = rng.randint(0, 15)
        rows: list[dict[str, object]] = []
        for _ in range(nrows):
            row: dict[str, object] = {}
            for col in cols:
                pick = rng.randint(0, 5)
                if pick == 0:
                    row[col] = None
                elif pick == 1:
                    row[col] = rng.choice((True, False))
                elif pick == 2:
                    row[col] = rng.randint(-1000, 1000)
                elif pick == 3:
                    row[col] = round(rng.uniform(-100, 100), 4)
                else:
                    row[col] = _rand_text(rng, sep=sep)
            rows.append(row)
        data: Any = tuple(rows) if rng.random() < 0.3 else rows
        use_schema = cols if rng.random() < 0.5 else None
        dumped = dump(data, sep=sep, schema=use_schema)
        if not rows:
            assert load(dumped, sep=sep) == []
            continue
        assert not dumped.endswith("\n")
        assert len(dumped.splitlines()) == 1 + len(rows)
        expected = _stringify(rows)
        assert load(dumped, sep=sep) == expected
        assert load(dumped + "\n", sep=sep) == expected


def test_seeded_random_malformed_toon_never_crashes_or_hangs() -> None:
    """Deterministic fuzz test: arbitrary strings never crash or hang toon.load."""
    rng = random.Random(20261230)
    pool = [
        '"',
        "{",
        "}",
        "\t",
        ",",
        "|",
        "\n",
        "\r",
        "\\",
        "n",
        "t",
        "u",
        "0",
        "a",
        " ",
    ]
    for _ in range(200):
        sep = rng.choice(("\t", ",", "|"))
        raw = "".join(rng.choice(pool) for _ in range(rng.randint(0, 80)))
        parsed = load(raw, sep=sep)
        assert isinstance(parsed, list)
        assert all(
            isinstance(row, dict)
            and all(isinstance(k, str) and isinstance(v, str) for k, v in row.items())
            for row in parsed
        )


def test_boolean_cells_quoted_when_containing_separator() -> None:
    """Boolean cells pass through quoting when sep appears in 'true'/'false'."""
    dumped = dump([{"flag": True, "other": False}], sep="t")
    assert '"true"' in dumped
    assert load(dumped, sep="t") == [{"flag": "true", "other": "false"}]
