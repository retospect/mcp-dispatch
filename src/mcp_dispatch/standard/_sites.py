"""Locate one independent alteration per eligible syntax node."""

import ast
from collections.abc import Iterator, Mapping
from dataclasses import dataclass

from ._records import Breach
from ._source import Source

_COMPARISONS: dict[type[ast.cmpop], type[ast.cmpop]] = {
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Lt: ast.GtE,
    ast.GtE: ast.Lt,
    ast.Gt: ast.LtE,
    ast.LtE: ast.Gt,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}
_BINARY: dict[type[ast.operator], type[ast.operator]] = {
    ast.Add: ast.Sub,
    ast.Sub: ast.Add,
    ast.Mult: ast.Div,
    ast.Div: ast.Mult,
    ast.FloorDiv: ast.Mult,
    ast.Mod: ast.Mult,
    ast.Pow: ast.Mult,
}
type Node = ast.Compare | ast.BinOp | ast.Constant | ast.Return


def _change(node: Node) -> str | None:
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        opposite = _COMPARISONS[type(node.ops[0])]
        return ast.unparse(ast.Compare(node.left, [opposite()], node.comparators))
    if isinstance(node, ast.BinOp) and (op := _BINARY.get(type(node.op))):
        return ast.unparse(ast.BinOp(node.left, op(), node.right))
    if isinstance(node, ast.Constant) and type(node.value) is bool:
        return str(not node.value)
    if isinstance(node, ast.Return) and node.value is not None:
        if not (isinstance(node.value, ast.Constant) and node.value.value is None):
            return "return None"
    return None


@dataclass(frozen=True)
class Site:
    source: Source
    node: Node
    symbol: str
    replacement: str
    tests: tuple[str, ...]

    def altered(self) -> bytes:
        """AST columns count UTF-8 bytes. Keep every other statement in place."""
        node = self.node
        assert node.end_lineno is not None and node.end_col_offset is not None
        lines = self.source.text.encode().splitlines(keepends=True)
        start = node.lineno - 1
        end = node.end_lineno - 1
        before = b"".join(lines[:start]) + lines[start][: node.col_offset]
        after = lines[end][node.end_col_offset :] + b"".join(lines[end + 1 :])
        text = self.replacement
        if isinstance(node, ast.Compare | ast.BinOp):
            text = f"({text})"
        return before + text.encode() + after

    def finding(self) -> Breach:
        original = ast.get_source_segment(self.source.text, self.node)
        text = (
            f"{self.source.file}:{self.node.lineno}:{self.node.col_offset + 1} "
            f"Test the difference between {original!r} and {self.replacement!r}."
        )
        return Breach(
            "tests.mutation",
            self.source.unit,
            self.source.file,
            self.symbol,
            self.node.lineno,
            None,
            text,
        )


def _nodes(
    node: ast.AST, prefix: str = "", symbol: str = ""
) -> Iterator[tuple[Node, str]]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        prefix += node.name + "."
        if not isinstance(node, ast.ClassDef):
            symbol = prefix[:-1]
    if isinstance(node, ast.Compare | ast.BinOp | ast.Constant | ast.Return):
        yield node, symbol
    for child in ast.iter_child_nodes(node):
        yield from _nodes(child, prefix, symbol)


def sites(
    source: Source,
    changed: frozenset[int],
    contexts: Mapping[int, tuple[str, ...]],
    unit_tests: frozenset[str],
) -> list[Site]:
    """Only unit tests executing the node's first line can select a site."""
    tests = {
        line: tuple(sorted(unit_tests.intersection(contexts[line])))
        for line in changed & contexts.keys()
    }
    found = []
    for node, symbol in _nodes(source.tree):
        if ids := tests.get(node.lineno):
            if replacement := _change(node):
                found.append(Site(source, node, symbol, replacement, ids))
    return sorted(found, key=lambda s: (s.node.lineno, s.node.col_offset))
