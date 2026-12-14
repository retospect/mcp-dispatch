"""Count code in each file, function and owning unit."""

import ast
from collections import Counter
from collections.abc import Iterable

from ._records import Breach
from ._rules import LIMITS
from ._source import Source, definitions

_FILE = LIMITS["size.file"]
_FUNCTION = LIMITS["size.function"]
_UNIT = LIMITS["size.unit"]
type Function = ast.FunctionDef | ast.AsyncFunctionDef


def _counts(text: str) -> tuple[list[int], set[int]]:
    """Prefix totals let nested definitions use the same physical lines."""
    totals = [0]
    decorators = set()
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.lstrip()
        if stripped.startswith("@"):
            decorators.add(len(totals))
        totals.append(totals[-1] + (bool(stripped) and not stripped.startswith("#")))
    return totals, decorators


def unit_sizes(sources: Iterable[Source]) -> list[Breach]:
    totals: Counter[str] = Counter()
    for source in sources:
        counts, _ = _counts(source.text)
        totals[source.unit] += counts[-1]
    return [
        Breach(
            "size.unit",
            unit,
            "",
            "",
            lines,
            _UNIT,
            f"Reduce {unit} from {lines} source lines to {_UNIT} or fewer.",
        )
        for unit, lines in totals.items()
        if lines > _UNIT
    ]


def _target(node: Function, body: list[ast.stmt]) -> ast.expr | None:
    match body:
        case [ast.Return(value=value) | ast.Expr(value=value)]:
            if isinstance(value, ast.Await):
                value = value.value
        case _:
            return None
    if not isinstance(value, ast.Call):
        return None
    args = node.args
    if args.vararg or args.kwarg:
        return None
    params = [p.arg for p in (*args.posonlyargs, *args.args, *args.kwonlyargs)]
    if params and params[0] in ("self", "cls"):
        params = params[1:]
    if not params or any(k.arg is None for k in value.keywords):
        return None
    values = [*value.args, *(k.value for k in value.keywords)]
    if [v.id if isinstance(v, ast.Name) else None for v in values] != params:
        return None
    return value.func


def _length(body: list[ast.stmt], counts: list[int], decorators: set[int]) -> int:
    if not body:
        return 0
    first = body[0]
    start = first.lineno
    if isinstance(first, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
        if first.decorator_list:
            start = first.decorator_list[0].lineno
            while start > 1 and start not in decorators:
                start -= 1
    end = body[-1].end_lineno
    assert end is not None
    return counts[end] - counts[start - 1]


def sizes(source: Source, public: frozenset[ast.stmt]) -> list[Breach]:
    """Only the exact exported definition is exempt from the forwarder rule."""
    counts, decorators = _counts(source.text)
    issues = []
    file, unit = source.file, source.unit

    def excess(check: str, name: str, actual: int, limit: int) -> None:
        if actual > limit:
            place = f"{file} {name}" if name else file
            text = f"Reduce {place} from {actual} code lines to {limit} or fewer."
            issues.append(Breach(check, unit, file, name, actual, limit, text))

    excess("size.file", "", counts[-1], _FILE)
    for name, node in definitions(source.tree):
        if isinstance(node, ast.ClassDef):
            continue
        body = node.body[1:] if ast.get_docstring(node) is not None else node.body
        excess("size.function", name, _length(body, counts, decorators), _FUNCTION)
        if node not in public and (target := _target(node, body)):
            callee = ast.get_source_segment(source.text, target)
            issues.append(
                Breach(
                    "size.forwarder",
                    unit,
                    file,
                    name,
                    1,
                    0,
                    f"{file} Replace {name} with a direct call to {callee}.",
                )
            )
    return issues
