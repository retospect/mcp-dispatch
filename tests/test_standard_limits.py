"""Bounds apply separately to a file, function and owning unit."""

import ast

from mcp_dispatch.standard._size import sizes, unit_sizes
from mcp_dispatch.standard._source import Source


def source(text: str, unit: str = "core", name: str = "a") -> Source:
    return Source(f"src/lib/{name}.py", unit, text, ast.parse(text))


def test_the_unit_limit_holds_for_each_owner_independently() -> None:
    """A strong sibling cannot absorb another unit's excess."""
    left = source("x = 0\n" * 4000)
    right = source("y = 0\n" * 4000, "api", "b")
    assert unit_sizes([left, right]) == []
    exact = source("z = 1\n" * 2000, name="c")
    assert unit_sizes([left, right, exact]) == []
    extra = source("\n# not counted\nfrom lib import a\n", name="d")
    (issue,) = unit_sizes([left, right, exact, extra])
    assert (issue.check, issue.unit, issue.file) == ("size.unit", "core", "")
    assert (issue.measured, issue.limit) == (6001, 6000)


def test_the_first_nested_decorator_belongs_to_the_enclosing_body() -> None:
    """A nested declaration includes its decorator when counting the parent."""
    text = "def outer():\n    @decorate\n    def inside():\n" + "        pass\n" * 39
    (issue,) = sizes(source(text), frozenset())
    assert (issue.check, issue.symbol, issue.measured) == ("size.function", "outer", 41)


def test_blank_lines_comments_and_a_body_docstring_do_not_spend_the_budget() -> None:
    """A docstring counts in its file while only the statements count inside."""
    text = (
        "def f(\n    a,\n):\n"
        '    """First line.\n    Second line."""\n'
        + "    # a full line\n\n    pass  # inline\n" * 40
        + "x = 1\n" * 355
    )
    assert sizes(source(text), frozenset()) == []
    (issue,) = sizes(source(text + "y = 2\n"), frozenset())
    assert (issue.check, issue.measured, issue.limit) == ("size.file", 401, 400)


def test_definition_discovery_ignores_deep_arithmetic() -> None:
    """A long expression cannot make a shallow definition overflow the stack."""
    text = "def f():\n    return " + "+".join(["1"] * 1100)
    assert sizes(source(text), frozenset()) == []


def test_only_private_exact_forwarders_are_reported() -> None:
    """Await and keyword passing still forward, reordering and defaults do not."""
    module = source(
        """
def public(a): return target(a)
def private(a, /, *, b):
    '''Pass the names through.'''
    return target(a, b=b)
def reordered(a, b): return target(b, a)
def repeated(a, b): return target(a, a)
def transformed(a): return target(a + 1)
def extra(a): return target(a, b=1)
def no_args(): return target()
def star(*args): return target(*args)
def mapping(**kwargs): return target(**kwargs)
def expanded(arg): return target(**arg)
def prepare(a):
    validate(a)
    return target(a)

class Adapter:
    def ping(self): self.client.ping()
    async def save(self, payload): await self.client.save(payload)
    @classmethod
    def load(cls, key): return cls.read(key)
    def get(self, key): return self.read(key)
"""
    )
    exposed = frozenset(
        node
        for node in ast.walk(module.tree)
        if isinstance(node, ast.FunctionDef) and node.name in {"public", "get"}
    )
    issues = sizes(module, exposed)
    assert {issue.symbol for issue in issues} == {
        "private",
        "Adapter.save",
        "Adapter.load",
    }
    assert all(
        (issue.check, issue.measured, issue.limit) == ("size.forwarder", 1, 0)
        for issue in issues
    )
    assert any("self.client.save" in issue.text for issue in issues)


def test_an_async_method_and_its_nested_function_are_measured_separately() -> None:
    """Both body lengths include the inner statements exactly once."""
    text = (
        "class Adapter:\n"
        "    async def save(self):\n"
        "        def write():\n" + "            pass\n" * 41
    )
    found = sizes(source(text), frozenset())
    assert {b.symbol: b.measured for b in found} == {
        "Adapter.save": 42,
        "Adapter.save.write": 41,
    }


def test_the_at_sign_can_precede_the_decorator_expression_by_a_line() -> None:
    """The first decorator includes the opening line of its parentheses."""
    text = (
        "def outer():\n"
        "    @(\n"
        "        decorate)\n"
        "    def inside():\n" + "        pass\n" * 38
    )
    (issue,) = sizes(source(text), frozenset())
    assert (issue.symbol, issue.measured) == ("outer", 41)


def test_a_very_deep_call_target_needs_no_recursive_rendering() -> None:
    """A valid attribute chain can exceed the recursion limit for unparse."""
    target = "obj" + ".a" * 1100
    (issue,) = sizes(source(f"def f(x): return {target}(x)"), frozenset())
    assert target in issue.text


def test_a_docstring_only_function_has_no_counted_body() -> None:
    """Documentation alone has no executable body lines."""
    assert sizes(source("def doc(): 'Docstring.'"), frozenset()) == []
