"""Only promises made by the package appear in its static API."""

import ast

import pytest

from mcp_dispatch.standard._doors import changes, inventory
from mcp_dispatch.standard._size import sizes
from mcp_dispatch.standard._source import Source

ROOTS = frozenset({"pkg"})


def module(path: str, text: str) -> Source:
    return Source(f"src/pkg/{path}.py", "lib", text, ast.parse(text))


def test_reexports_and_an_entry_point_reveal_only_the_promised_rows() -> None:
    """A private base can provide a method without becoming a public class."""
    sources = {
        "pkg": module(
            "__init__",
            "from .impl import fetch as load, LIMITS\n"
            "from pathlib import Path\nfrom pkg import helpers\n"
            "__all__ = ['load', 'LIMITS', 'Path', 'helpers']\n",
        ),
        "pkg.impl": module(
            "impl",
            "from ._base import Parent\n"
            "raise RuntimeError('the checker must never import me')\n"
            "LIMITS = {'count': 2}\n"
            "async def fetch(q: str) -> int:\n"
            "    'Find.'\n    return await go(q)\n"
            "class Tool(Parent):\n"
            "    'Tool.'\n    first: str\n"
            "    def save(self, x: str) -> None:\n"
            "        'Save.'\n        persist(x)\n",
        ),
        "pkg._base": module(
            "_base",
            "class Parent:\n"
            "    first: int\n    second: float\n"
            "    def __init__(self) -> None: pass\n"
            "    def _hidden(self): pass\n"
            "    def save(self): pass\n"
            "    @classmethod\n"
            "    def get(cls, i: int) -> str:\n        'Lookup.'\n        return read(i)\n",
        ),
        "pkg.helpers": module("helpers", "def hidden(x): return go(x)"),
    }
    result = inventory(
        sources,
        roots=ROOTS,
        scripts={"tool": "pkg.cli:main"},
        entry_points={"group": {"demo": "pkg.impl:Tool"}},
    )
    assert result.breaches == ()
    assert result.rows == tuple(
        sorted(
            [
                'scripts:tool = "pkg.cli:main"',
                'entry-points:group:demo = "pkg.impl:Tool"',
                'names:pkg.load = "async (q: str) -> int"',
                '''names:pkg.LIMITS = "{'count': 2}"''',
                'names:pkg.Path = "from pathlib"',
                'names:pkg.helpers = "module"',
                'names:pkg.impl.Tool = "class(Parent)"',
                'names:pkg.impl.Tool.__init__ = "(self) -> None"',
                'names:pkg.impl.Tool.first = "str"',
                'names:pkg.impl.Tool.second = "float"',
                'names:pkg.impl.Tool.get = "classmethod (cls, i: int) -> str"',
                'names:pkg.impl.Tool.save = "(self, x: str) -> None"',
            ]
        )
    )
    assert sizes(sources["pkg.impl"], result.public["pkg.impl"]) == []
    assert sizes(sources["pkg._base"], result.public["pkg._base"]) == []
    (violation,) = sizes(sources["pkg.helpers"], result.public["pkg.helpers"])
    assert violation.symbol == "hidden"


@pytest.mark.parametrize(
    "text",
    [
        "def f(): pass",
        "__all__ = ['missing']",
        "__all__ = ['f']\nfrom .broken import f",
        "__all__ = ['f']\nfrom . import f",
        "__all__ = ['f']\nfrom .impl import f",
        "__all__ = ['f']\n__all__ += ['f']\ndef f(): pass",
        "__all__ = list()",
    ],
)
def test_incomplete_exports_discard_all_rows_and_skip_quality_checks(text: str) -> None:
    """Even a valid sibling cannot substitute for an unresolved public name."""
    sources = {
        "pkg": module("__init__", text),
        "pkg.impl": module(
            "impl", "from pkg import f\n__all__ = ['g']\ndef g(a): pass"
        ),
    }
    result = inventory(sources, roots=ROOTS)
    assert result.rows is None
    assert result.breaches
    assert {issue.check for issue in result.breaches} == {"doors.literal"}
    assert all(issue.file.endswith("__init__.py") for issue in result.breaches)


def test_the_last_definition_supplies_documentation_and_typing() -> None:
    """Defects are attributed to the defining file, once per definition."""
    sources = {
        "pkg": module("__init__", "from .api import x\n__all__ = ['x']"),
        "pkg.api": module(
            "api",
            "__all__ = ['x']\ndef x() -> None: 'First.'\ndef x(z): pass",
        ),
    }
    result = inventory(sources, roots=ROOTS)
    assert result.rows == ('names:pkg.api.x = "(z)"', 'names:pkg.x = "(z)"')
    assert [(b.check, b.file, b.symbol) for b in result.breaches] == [
        ("doors.documented", "src/pkg/api.py", "x"),
        ("doors.typed", "src/pkg/api.py", "x"),
    ]


def test_a_conditional_name_is_opaque_and_an_unexported_module_promises_nothing() -> (
    None
):
    """The reader cannot assume a runtime condition or import a dependency."""
    result = inventory(
        {
            "pkg": module("__init__", "__all__ = ['x']\nif enabled:\n    x = 1"),
            "pkg.other": module("other", "def maybe(): pass"),
        },
        roots=ROOTS,
    )
    assert result.rows == ('names:pkg.x = ""',)


def test_a_missing_initializer_differs_from_a_base_before_creation() -> None:
    """An absent required root cannot report an empty but valid API."""
    assert inventory({}, roots=frozenset()).rows == ()
    assert inventory({}, roots=ROOTS).rows is None
    assert inventory({"pkg": module("wrong", "__all__ = []")}, roots=ROOTS).rows is None


def test_public_changes_use_the_full_row_key_and_the_right_revision() -> None:
    """Only a changed value uses the new row, a deletion keeps the old one."""
    before = inventory(
        {"pkg": module("__init__", "__all__ = ['open', 'x']\nx = 2\ndef open(): pass")},
        roots=ROOTS,
        scripts={"open": "pkg:open"},
    )
    after = inventory(
        {
            "pkg": module(
                "__init__", "__all__ = ['open', 'y']\ny = 'a = b'\ndef open(n): pass"
            )
        },
        roots=ROOTS,
        scripts={"open": "pkg:open"},
    )
    assert changes(before, after) == {
        "added": ('''names:pkg.y = "'a = b'"''',),
        "removed": ('names:pkg.x = "2"',),
        "changed": ('names:pkg.open = "(n)"',),
    }
    broken = inventory({}, roots=ROOTS)
    assert changes(broken, after) is None
    assert changes(before, broken) is None


def test_a_shared_ancestor_is_measured_only_once() -> None:
    """An override on the nearer right base wins over the distant parent."""
    src = module(
        "__init__",
        "class A:\n    @property\n    def data(self) -> int: pass\n"
        "class B(A): pass\n"
        "class C(A):\n    @property\n    def data(self) -> str: pass\n"
        "class D(B, C): pass\n__all__ = ['D']",
    )
    result = inventory({"pkg": src}, roots=ROOTS)
    assert result.rows == (
        'names:pkg.D = "class(B, C)"',
        'names:pkg.D.data = "property (self) -> str"',
    )
    assert {node.lineno for node in result.public["pkg"]} == {7, 8}


def test_a_package_export_can_have_the_same_name_as_a_submodule() -> None:
    """Follow the explicit package binding when importing a function."""
    sources = {
        "pkg": module("__init__", "from .run import run\n__all__ = []"),
        "pkg.run": module("run", "def run(x): pass"),
        "pkg.api": module("api", "from pkg import run\n__all__ = ['run']"),
    }
    result = inventory(sources, roots=ROOTS)
    assert result.rows == ('names:pkg.api.run = "(x)"',)
    assert {b.check for b in result.breaches} == {"doors.documented", "doors.typed"}


@pytest.mark.parametrize("final", ["f = 1", "def f(x): return x + 1"])
def test_a_replaced_definition_does_not_get_a_public_exemption(final: str) -> None:
    """A later binding is the one clients see."""
    src = module("__init__", "__all__ = ['f']\ndef f(x): return go(x)\n" + final)
    result = inventory({"pkg": src}, roots=ROOTS)
    (issue,) = sizes(src, result.public["pkg"])
    assert (issue.check, issue.symbol) == ("size.forwarder", "f")


def test_a_shadowed_base_method_is_no_longer_accessible() -> None:
    """An ordinary assignment can remove an inherited method."""
    src = module(
        "__init__",
        "class Parent:\n    def go(self, x): return target(x)\n"
        "class Child(Parent):\n    'Child.'\n    go = None\n"
        "__all__ = ['Child']",
    )
    result = inventory({"pkg": src}, roots=ROOTS)
    assert result.rows == ('names:pkg.Child = "class(Parent)"',)
    assert result.breaches == ()
    assert [b.symbol for b in sizes(src, result.public["pkg"])] == ["Parent.go"]


def test_a_nested_entry_point_class_supplies_rows_but_an_alias_is_opaque() -> None:
    """A nested provider can be named directly in packaging metadata."""
    src = module(
        "__init__",
        "type ID = int\n__all__ = ['ID']\n"
        "class Outer:\n    class Provider:\n        field: str\n",
    )
    result = inventory(
        {"pkg": src}, roots=ROOTS, entry_points={"p": {"t": "pkg:Outer.Provider"}}
    )
    assert result.rows == (
        'entry-points:p:t = "pkg:Outer.Provider"',
        'names:pkg.ID = ""',
        'names:pkg.Outer.Provider = "class()"',
        'names:pkg.Outer.Provider.field = "str"',
    )


def test_a_dotted_target_is_not_a_name_in_a_module_export_list() -> None:
    """A nested class can be targeted by metadata, not imported by dotted attribute."""
    src = module(
        "__init__",
        "class Outer:\n    class Provider: pass\n__all__ = ['Outer.Provider']",
    )
    result = inventory({"pkg": src}, roots=ROOTS)
    assert result.rows is None
    assert [b.check for b in result.breaches] == ["doors.literal"]


def test_a_shadowed_nested_class_does_not_populate_entry_point_rows() -> None:
    """Only real class bindings expand into names rows."""
    src = module(
        "__init__",
        "class Outer:\n    class Provider: pass\n    Provider = 1\n__all__ = []",
    )
    result = inventory(
        {"pkg": src}, roots=ROOTS, entry_points={"p": {"t": "pkg:Outer.Provider"}}
    )
    assert result.rows == ('entry-points:p:t = "pkg:Outer.Provider"',)


@pytest.mark.parametrize(
    "change",
    [
        "del x",
        "removed = __all__.pop()",
        "__all__.append('y')",
        "if (__all__ := []): pass",
        "__all__[0] = 'y'",
        "if debug: __all__ = []",
        "del __all__",
        "for __all__ in lists: pass",
    ],
)
def test_a_mutation_cannot_hide_a_broken_interface(change: str) -> None:
    """A sole literal can still be invalidated by a later operation."""
    src = module("__init__", "x = 1\n__all__ = ['x']\n" + change)
    result = inventory({"pkg": src}, roots=ROOTS)
    assert result.rows is None
    assert [b.check for b in result.breaches] == ["doors.literal"]


def test_a_deep_default_does_not_crash_the_checker() -> None:
    """A rendering failure identifies the source instead of emitting partial rows."""
    expression = " + ".join(["1"] * 1100)
    src = module("__init__", f"__all__ = ['f']\ndef f(x={expression}): pass")
    result = inventory({"pkg": src}, roots=ROOTS)
    assert result.rows is None
    (issue,) = result.breaches
    assert (issue.check, issue.symbol, issue.file) == ("doors.literal", "f", src.file)


def test_ambiguous_names_cannot_collapse_to_a_single_change() -> None:
    """A class member and a module export cannot claim the same row."""
    sources = {
        "pkg": module("__init__", "__all__ = ['A']\nclass A:\n    x: str"),
        "pkg.A": module("A", "__all__ = ['x']\nx = 3"),
    }
    result = inventory(sources, roots=ROOTS)
    assert result.rows is None
    assert {b.check for b in result.breaches} == {"doors.literal"}


def test_only_classes_expand_entry_points() -> None:
    """External and function targets still contribute their own metadata."""
    src = module("__init__", "__all__ = []\ndef local(): pass")
    result = inventory(
        {"pkg": src},
        roots=ROOTS,
        entry_points={
            "p": {"a": "pkg:local", "b": "pkg:local.child", "c": "other:Outer.Inner"}
        },
    )
    assert result.rows == (
        'entry-points:p:a = "pkg:local"',
        'entry-points:p:b = "pkg:local.child"',
        'entry-points:p:c = "other:Outer.Inner"',
    )
