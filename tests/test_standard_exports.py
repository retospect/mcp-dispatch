"""Only unconditional, literal export lists define a public surface."""

import ast

import pytest

from mcp_dispatch.standard._exports import export_names
from mcp_dispatch.standard._source import Source


def module(text: str) -> Source:
    return Source("src/pkg/api.py", "tools", text, ast.parse(text))


def test_exports_are_ordered_and_deduplicated() -> None:
    """An annotation on a literal list still gives one row per name."""
    src = module("__all__: list[str] = ['z', 'a', 'z']")
    assert export_names("pkg.api", src, root=False) == (("z", "a"), [])


def test_locals_do_not_replace_a_module_declaration() -> None:
    """Ignore local writes and ordinary reads of the module export list."""
    src = module(
        "__all__ = []\n"
        "class A:\n    __all__ = 1\n"
        "def f():\n    __all__ = 2\n"
        "f2 = lambda: __all__.copy()\n"
        "saved = __all__.copy()"
    )
    assert export_names("pkg.api", src, root=True) == ((), [])


@pytest.mark.parametrize(
    "text",
    [
        "__all__ = [1]",
        "__all__ = [*names]",
        "__all__ = ('x',)",
        "__all__ = ['x']\n__all__ = ['y']",
        "from elsewhere import __all__",
        "def __all__(): pass",
    ],
)
def test_a_nonliteral_declaration_invalidates_an_optional_module(text: str) -> None:
    """Once declared, exports must be readable even outside the root."""
    src = module(text)
    names, issues = export_names("pkg.api", src, root=False)
    assert not names
    (issue,) = issues
    assert (issue.check, issue.unit, issue.file, issue.symbol) == (
        "doors.literal",
        "tools",
        src.file,
        "__all__",
    )
    assert "pkg.api" in issue.text


def test_a_private_component_excludes_a_nonroot_module() -> None:
    """Only reexports can expose a private module's names."""
    src = module("__all__ = computed()")
    assert export_names("pkg._internal.api", src, root=False) == ((), [])
    assert export_names("_root", src, root=True)[1]
