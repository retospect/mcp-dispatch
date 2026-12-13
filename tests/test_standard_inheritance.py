"""Only ancestors defined inside the checked distribution count."""

import ast

from mcp_dispatch.standard._inheritance import inheritance
from mcp_dispatch.standard._source import Source


def module(path: str, text: str) -> Source:
    return Source(f"src/{path}.py", "core", text, ast.parse(text))


def test_the_longest_local_chain_survives_imports_and_a_reexport() -> None:
    """Only the third ancestor crosses the limit, even with multiple bases."""
    sources = {
        "pkg": module("pkg/__init__", "from .a import Child as Public"),
        "pkg.a": module(
            "pkg/a",
            "from external import Unknown\n"
            "raise RuntimeError('never import me')\n"
            "class Parent(Unknown): pass\n"
            "class Child(Parent): pass\n",
        ),
        "pkg.b": module(
            "pkg/b",
            "from . import Public as Base\nclass Grandchild(Base[int]): pass\n",
        ),
        "pkg.c": module(
            "pkg/c",
            "import pkg.b as parent\n"
            "from pkg.a import Parent\n"
            "class Last(Parent, parent.Grandchild): pass\n",
        ),
    }
    (issue,) = inheritance(sources)
    assert (issue.check, issue.symbol, issue.measured, issue.limit) == (
        "size.inheritance",
        "Last",
        3,
        2,
    )
    assert (issue.unit, issue.file) == ("core", "src/pkg/c.py")
    assert "Last" in issue.text


def test_a_dotted_import_and_a_sibling_class_resolve_without_guessing() -> None:
    """A same-named external parent contributes nothing to the chain."""
    sources = {
        "pkg.base": module(
            "pkg/base", "class A: pass\nclass B(A): pass\nclass C(B): pass\n"
        ),
        "pkg.sub.task": module(
            "pkg/sub/task",
            "import pkg.base\nfrom ..base import C\nimport other\n"
            "class D(pkg.base.C): pass\nclass E(C): pass\n"
            "class F(other.C): pass\nclass G(D): pass\n",
        ),
    }
    assert {i.symbol: i.measured for i in inheritance(sources)} == {
        "D": 3,
        "E": 3,
        "G": 4,
    }


def test_an_alias_cycle_does_not_hide_unrelated_classes() -> None:
    """Following a name through two reexports terminates without an import."""
    sources = {
        "pkg.a": module("pkg/a", "from .b import X"),
        "pkg.b": module(
            "pkg/b",
            "from .a import X\nclass A(X): pass\nclass B(A): pass\n"
            "class C(B): pass\nclass D(C): pass",
        ),
    }
    assert [issue.symbol for issue in inheritance(sources)] == ["D"]


def test_later_imports_and_redefinitions_cannot_change_existing_bases() -> None:
    """A definition can extend an earlier definition of the same name."""
    src = module(
        "pkg/a",
        "class A: pass\nclass B(A): pass\nclass B(B): pass\n"
        "class D(B): pass\nfrom external import A\nclass E(A): pass\n",
    )
    assert [(b.symbol, b.measured) for b in inheritance({"pkg.a": src})] == [("D", 3)]


def test_nested_class_names_are_resolved_in_their_defining_scope() -> None:
    """A local base and a sibling from another scope must stay distinct."""
    chain = (
        "    class A: pass\n    class B(A): pass\n"
        "    class C(B): pass\n    class D(C): pass\n"
    )
    src = module("pkg/a", "class Outer:\n" + chain + "def factory():\n" + chain)
    assert {b.symbol for b in inheritance({"pkg.a": src})} == {"Outer.D", "factory.D"}


def test_cycles_do_not_break_measurement_of_an_independent_class() -> None:
    """Cyclic imports cannot establish a finite inheritance depth."""
    sources = {
        "pkg.a": module("pkg/a", "from .b import B\nclass A(B): pass"),
        "pkg.b": module("pkg/b", "from .a import A\nclass B(A): pass\nclass C: pass"),
    }
    assert {b.symbol for b in inheritance(sources)} == {"A", "B"}


def test_assignments_and_function_parameters_can_shadow_local_classes() -> None:
    """An alias preserves the base until the binding is replaced."""
    src = module(
        "pkg/a",
        "class A: pass\nclass B(A): pass\nclass C(B): pass\n"
        "Alias = C\nclass D(Alias): pass\n"
        "def make(C):\n    class Local(C): pass\n"
        "C = object\nclass External(C): pass\n",
    )
    assert [b.symbol for b in inheritance({"pkg.a": src})] == ["D"]


def test_a_factory_call_does_not_count_as_a_local_class() -> None:
    """A computed base and an import past the root give no local ancestor."""
    src = module("pkg/a", "from ...lib import Base\nclass Item(factory(Base)): pass")
    assert inheritance({"pkg.a": src}) == []
