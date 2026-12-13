"""Values of published rows, including Python-only signature details."""

import ast

from mcp_dispatch.standard._door_values import (
    assigned,
    class_header,
    row,
    signature,
    untyped,
)


def _function(source: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    node = ast.parse(source).body[0]
    assert isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    return node


def _class(source: str) -> ast.ClassDef:
    node = ast.parse(source).body[0]
    assert isinstance(node, ast.ClassDef)
    return node


def _assigned(source: str) -> ast.Assign | ast.AnnAssign:
    node = ast.parse(source).body[0]
    assert isinstance(node, (ast.Assign, ast.AnnAssign))
    return node


def test_row_quotes_value_and_preserves_unicode():
    """Row renders the key and a JSON-quoted Unicode value."""
    value = 'say "hi" \\ café'
    assert row("names:pkg.f", value) == 'names:pkg.f = "say \\"hi\\" \\\\ café"'


def test_signature_keeps_positional_and_keyword_markers():
    """Signature keeps pos-only and keyword-only markers."""
    node = _function("def f(a: int, /, b: str, *, c: bool) -> None: pass")
    assert signature(node) == "(a: int, /, b: str, *, c: bool) -> None"


def test_signature_omits_result_without_annotation():
    """Signature has no arrow when the return is unannotated."""
    node = _function("def f(a): pass")
    assert signature(node) == "(a)"


def test_signature_prefixes_async_functions():
    """Async signatures start with async."""
    node = _function("async def f(x: int) -> str: pass")
    assert signature(node) == "async (x: int) -> str"


def test_signature_prefixes_method_decorators():
    """Method signatures name the decorator kind."""
    cases = [
        (
            "@classmethod\ndef make(cls, x: int) -> int: pass",
            "classmethod (cls, x: int) -> int",
        ),
        (
            "@staticmethod\ndef run(x: int) -> int: pass",
            "staticmethod (x: int) -> int",
        ),
        (
            "@property\ndef value(self) -> int: pass",
            "property (self) -> int",
        ),
        (
            "@builtins.staticmethod\ndef run(x: int) -> int: pass",
            "staticmethod (x: int) -> int",
        ),
        ("@other\n@classmethod\nasync def load(cls): pass", "classmethod async (cls)"),
    ]
    for source, expected in cases:
        assert signature(_function(source), method=True) == expected


def test_signature_method_keeps_self_without_decorator():
    """An undecorated method keeps self and adds no prefix."""
    node = _function("def f(self, x: int) -> int: pass")
    assert signature(node, method=True) == "(self, x: int) -> int"


def test_untyped_accepts_annotated_parameters_and_return():
    """Untyped is false when parameters and return are annotated."""
    node = _function(
        "def f(a: int, /, b: str, *args: float, c: bool, **kwargs: int) -> None: pass"
    )
    assert untyped(node) is False


def test_untyped_ignores_self_and_cls():
    """Self and cls do not need annotations."""
    assert not untyped(_function("def f(self, cls, x: int) -> int: pass"))


def test_untyped_flags_missing_parameter_annotations():
    """A missing argument annotation makes untyped true."""
    node = _function("def f(x) -> int: pass")
    assert untyped(node) is True


def test_untyped_checks_varargs_and_kwargs():
    """Varargs and kwargs need annotations too."""
    missing_vararg = _function("def f(*args, **kwargs: int) -> int: pass")
    missing_kwarg = _function("def f(*args: int, **kwargs) -> int: pass")
    assert untyped(missing_vararg) is True
    assert untyped(missing_kwarg) is True


def test_untyped_flags_missing_return_annotation():
    """A missing return annotation makes untyped true."""
    node = _function("def f(x: int): pass")
    assert untyped(node) is True


def test_class_header_renders_empty_parentheses():
    """A class without bases renders class()."""
    assert class_header(_class("class C: pass")) == "class()"


def test_class_header_renders_bases_and_metaclass():
    """Bases and metaclass are unparsed into the header."""
    node = _class("class C(A, B, metaclass=M): pass")
    assert class_header(node) == "class(A, B, metaclass=M)"


def test_assigned_renders_literal_containers_and_negative_numbers():
    """Literal containers and negative numbers are unparsed."""
    node = _assigned("X = [1, -2, {'a': (True, None)}]")
    assert assigned(node) == "[1, -2, {'a': (True, None)}]"


def test_assigned_prefers_literal_value_for_annotated_assignment():
    """An annotated assignment with a literal renders the value."""
    node = _assigned("X: object = -1.5")
    assert assigned(node) == "-1.5"


def test_assigned_returns_annotation_for_nonliteral_value():
    """A nonliteral value falls back to the annotation."""
    node = _assigned("X: list[int] = [item for item in items]")
    assert assigned(node) == "list[int]"


def test_assigned_returns_annotation_for_bare_annotation():
    """A bare annotation has no value and renders the annotation."""
    node = _assigned("X: int")
    assert assigned(node) == "int"


def test_assigned_returns_empty_string_without_literal_or_annotation():
    """Nonliteral unannotated assignments render empty."""
    sources = (
        "X = compute()",
        "X = {1, 2}",
        "X = b'abc'",
        "X = [1, *rest]",
        "X = {**mapping}",
    )
    for source in sources:
        assert assigned(_assigned(source)) == ""
