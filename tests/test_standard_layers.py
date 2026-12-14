"""Static unit and import boundaries, including code which is never executed."""

import ast
from typing import Any

import pytest

from mcp_dispatch.standard._layers import layers
from mcp_dispatch.standard._owners import assign
from mcp_dispatch.standard._source import Source

FILES = {
    "pkg": "src/pkg/__init__.py",
    "pkg.a": "src/pkg/a.py",
    "pkg.ab": "src/pkg/ab.py",
    "pkg.b": "src/pkg/b/__init__.py",
    "pkg.b._secret": "src/pkg/b/_secret.py",
}
TESTS = frozenset({"tests/test_a.py", "tests/b/test_b.py", "tests/shared.py"})


def config() -> dict[str, Any]:
    return {
        "layers": [["a", "b"], ["ab", "b._secret"]],
        "integration": ["tests/shared.py"],
        "units": {
            "a": {
                "sources": [FILES["pkg"], FILES["pkg.a"], FILES["pkg.ab"]],
                "tests": ["tests/test_a.py"],
                "exports": ["pkg"],
                "requires": ["b"],
            },
            "b": {
                "sources": ["src/./pkg/b/"],
                "tests": ["tests/b"],
                "exports": ["pkg.b"],
                "requires": [],
            },
        },
    }


def test_default_owner_includes_initializers_and_excludes_shared_tests():
    """Only explicitly shared tests lack a unit."""
    options = config()
    del options["units"]
    result = assign("demo-dist", options, FILES, TESTS)
    assert not result.breaches
    assert set(result.sources.values()) == {"demo-dist"}
    assert set(result.sources) == set(FILES.values())
    assert result.tests["tests/shared.py"] is None
    assert result.tests["tests/b/test_b.py"] == "demo-dist"


def test_unit_prefixes_are_component_based():
    """Directory selectors have exact component boundaries and absorb nested files."""
    result = assign("example", config(), FILES, TESTS)
    assert not result.breaches
    assert result.sources[FILES["pkg"]] == "a"
    assert result.sources[FILES["pkg.ab"]] == "a"
    assert result.sources[FILES["pkg.b._secret"]] == "b"
    assert result.tests["tests/b/test_b.py"] == "b"
    assert result.tests["tests/shared.py"] is None


@pytest.mark.parametrize(
    ("field", "extra"),
    [
        ("sources", "../src/pkg"),
        ("sources", "/src/pkg"),
        ("sources", "src/pkg/bogus"),
        ("sources", "src/pkg/b/_secret.py"),
        ("sources", "src/pkg"),
        ("tests", "tests/b"),
        ("tests", "tests/shared.py"),
        ("tests", "tests/test_a.py"),
        ("exports", "pkg.b"),
        ("exports", "pkg.missing"),
        ("requires", "missing"),
        ("requires", "a"),
    ],
)
def test_missing_overlapping_and_invalid_selections_fail(field, extra):
    """Neither an overlap nor a reference outside a valid selection is ignored."""
    options = config()
    options["units"]["a"][field].append(extra)
    assert assign("example", options, FILES, TESTS).breaches


def test_cycle_and_gap_are_both_reported():
    """A missing source, an omitted test and a dependency cycle fail independently."""
    options = config()
    options["units"]["b"]["requires"] = ["a"]
    options["units"]["a"]["sources"].pop(0)
    options["units"]["b"]["tests"] = []
    issues = assign("example", options, FILES, TESTS).breaches
    assert {FILES["pkg"], "tests/b/test_b.py"} <= {b.file for b in issues}
    assert any("cycle" in b.text for b in issues)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("integration", "bad"),
        ("units", []),
        ("units", {}),
        ("units", {"a": {}}),
        ("units", {"a": {"tests": [1]}}),
        ("layers", "a"),
        ("layers", [["a", 1]]),
        ("invented", True),
    ],
)
def test_invalid_configuration_is_a_parse_breach(key, value):
    """Malformed inputs produce a named fault rather than an exception."""
    options = config()
    options[key] = value
    issues = assign("example", options, FILES, TESTS).breaches
    assert any(b.check == "form.parse" and key in b.symbol for b in issues)


def check(text: str, *, owner: str = "pkg.a", options: dict[str, Any] | None = None):
    options = config() if options is None else options
    layout = assign("example", options, FILES, TESTS)
    modules = {}
    for module, path in FILES.items():
        code = {"pkg.b": '__all__ = ["show"]\nshow = 1\nother = 3'}.get(module, "")
        if module == owner:
            code += "\n" + text
        modules[module] = Source(path, layout.sources[path], code, ast.parse(code))
    return layers(modules, layout)


@pytest.mark.parametrize(
    "text",
    [
        "from .ab import thing",
        "from . import ab",
        "import pkg.ab",
        "from .b import show",
        "from pkg import b as block\nblock.show",
        "import pkg.b\npkg.b.show",
        "import pkg.b as block\nblock.show",
        "from outside import helper",
    ],
)
def test_lower_layers_and_public_dependencies_are_visible(text):
    """A submodule import through the root resolves to the actual submodule."""
    assert not check(text)


@pytest.mark.parametrize(
    ("code", "target"),
    [
        ("from . import a", "pkg.a"),
        ("import pkg", "pkg"),
        ("from pkg import Type", "pkg"),
        ("if TYPE_CHECKING:\n    import pkg.a", "pkg.a"),
        ("def f():\n    from .a import name", "pkg.a"),
        ("import pkg.b._secret", "pkg.b._secret"),
        ("from .b import _secret", "pkg.b._secret"),
        ("from .b import other", "pkg.b"),
        ("from .b import *", "pkg.b"),
        ("from . import b as mod\nmod._hidden", "pkg.b"),
        ("import pkg.b\npkg.b.other", "pkg.b"),
        ("import pkg.b as mod\nmod._secret", "pkg.b._secret"),
    ],
)
def test_forbidden_edges_are_located_and_deduplicated(code, target):
    """Repeated forbidden imports report one pair, including nested imports."""
    (issue,) = check(code + "\n" + code, owner="pkg.ab")
    assert (issue.check, issue.unit, issue.file, issue.symbol) == (
        "layers.down",
        "a",
        FILES["pkg.ab"],
        target,
    )


def test_undeclared_dependencies_are_refused_even_for_an_exported_module():
    """Layer placement cannot create an undeclared edge."""
    options = config()
    options["units"]["a"]["requires"] = []
    (issue,) = check("from .b import show", options=options)
    assert issue.symbol == "pkg.b"


def test_listing_diagnostics_have_a_path_only_for_existing_modules():
    """Roots are implicit, every other module must occur exactly once."""
    options = config()
    options["layers"] = [["a", "b"], ["a", "b._secret", "missing"]]
    issues = check("", options=options)
    assert {(b.check, b.file) for b in issues} == {
        ("layers.listed", FILES["pkg.a"]),
        ("layers.listed", FILES["pkg.ab"]),
        ("layers.listed", ""),
    }


def test_multiple_roots_need_full_module_names():
    """An import from a same-unit sibling root still obeys the layer order."""
    files = {
        "first": "src/first/__init__.py",
        "first.a": "src/first/a.py",
        "second": "src/second/__init__.py",
        "second.b": "src/second/b.py",
    }
    layout = assign("dist", {"layers": [["first.a"], ["second.b"]]}, files, TESTS)
    sources = {}
    for name, file in files.items():
        code = "from first import a" if name == "second.b" else ""
        sources[name] = Source(file, "dist", code, ast.parse(code))
    (issue,) = layers(sources, layout)
    assert issue.symbol == "first.a"


def test_a_dotted_import_also_binds_the_package():
    """The unaliased parent can reach a forbidden sibling."""
    (issue,) = check("import pkg.b\npkg.a.something", owner="pkg.ab")
    assert issue.symbol == "pkg.a"


def test_an_alias_of_a_module_preserves_private_boundaries():
    """Assigning a local alias cannot make a private name public."""
    (issue,) = check("import pkg.b as block\nsecond=block\nsecond.other")
    assert issue.symbol == "pkg.b"


@pytest.mark.parametrize(
    "body",
    [
        "def f(block):\n    return block._impl",
        "block=load()\nblock._impl",
        "def f():\n    import other as block\n    return block._impl",
        "def f():\n    import pkg.b as private\n    return private.show\ndef g(private):\n    return private._impl",
    ],
)
def test_local_names_do_not_leak_between_scopes(body):
    """Rebinding a module alias ends its use as a module in the current scope."""
    assert not check("import pkg.b as block\n" + body)
