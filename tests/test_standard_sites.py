"""Expressions and context selection for advisory mutation."""

import ast

import pytest

from mcp_dispatch.standard._sites import sites
from mcp_dispatch.standard._source import Source


def module(text: str) -> Source:
    return Source("src/demo/code.py", "demo", text, ast.parse(text))


@pytest.mark.parametrize(
    "original,altered",
    [
        ("==", "!="),
        ("!=", "=="),
        ("<", ">="),
        (">=", "<"),
        (">", "<="),
        ("<=", ">"),
        ("is", "is not"),
        ("is not", "is"),
        ("in", "not in"),
        ("not in", "in"),
        ("+", "-"),
        ("-", "+"),
        ("*", "/"),
        ("/", "*"),
        ("//", "*"),
        ("%", "*"),
        ("**", "*"),
    ],
)
def test_one_operator_changes_per_site(original, altered):
    """Reverse both directions for every supported pair, including word operators."""
    source = module(f"value = a {original} b\n")
    (site,) = sites(source, frozenset({1}), {1: ("test",)}, frozenset({"test"}))
    assert site.altered() == f"value = (a {altered} b)\n".encode()
    assert site.finding().symbol == ""
    assert f"'a {original} b' and 'a {altered} b'" in site.finding().text


def test_a_nested_function_has_two_distinct_sites_on_the_same_line():
    """Only contexts from measured unit tests can trigger either mutation."""
    source = module(
        "class C:\n"
        "    async def method(self):\n"
        "        def nested(a, b):\n"
        "            return a < b\n"
    )
    contexts = {4: ("contract", "z", "", "integration", "a", "a")}
    selected = sites(source, frozenset({4}), contexts, frozenset({"a", "z"}))
    assert [s.tests for s in selected] == [("a", "z")] * 2
    assert [s.replacement for s in selected] == ["return None", "a >= b"]
    assert selected[0].altered().endswith(b"return None\n")
    assert selected[1].altered().endswith(b"return (a >= b)\n")
    for site in selected:
        finding = site.finding()
        assert finding.check == "tests.mutation"
        assert finding.file == source.file and finding.unit == "demo"
        assert finding.symbol == "C.method.nested"
        assert finding.measured == 4 and finding.limit is None


def test_nonsites_and_unexecuted_or_unchanged_lines_are_ignored():
    """Ignore None, plain returns, chained comparisons and other operators."""
    text = (
        "def f():\n    return\n    return None\n"
        "value = a < b < c\nflags = a | b\na = 1\nb = 0\n"
        "c = False\nd = True\ne = False\n"
    )
    source = module(text)
    changed = frozenset(range(1, 10))
    contexts = dict.fromkeys(range(1, 11), ("t",))
    contexts[8] = ("contract",)
    del contexts[9]
    assert not sites(source, changed, contexts, frozenset({"t"}))


def test_columns_preserve_non_ascii_text_and_expression_grouping():
    """Replace a multiline operand without changing its parent's precedence."""
    source = module("π = (a +\r\n     b) * c; ok = True and False\r\n")
    selected = sites(
        source, frozenset({1, 2}), {1: ("t",), 2: ("t",)}, frozenset({"t"})
    )
    assert [s.replacement for s in selected] == [
        "(a + b) / c",
        "a - b",
        "False",
        "True",
    ]
    assert (
        selected[1].altered().decode() == "π = ((a - b)) * c; ok = True and False\r\n"
    )
    assert selected[2].altered().decode().endswith("ok = False and False\r\n")
    assert selected[3].altered().decode().endswith("ok = True and True\r\n")
    assert all(ast.parse(s.altered()) for s in selected)
    assert source.text.endswith("ok = True and False\r\n")
