"""Parsed input shared by the static checks."""

import ast
from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class Source:
    """One module, identified relative to the project root."""

    file: str
    unit: str
    text: str
    tree: ast.Module


type Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef


def statements(node: ast.AST) -> Iterator[ast.stmt]:
    """Stay in this scope, including statement blocks but excluding expressions."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.stmt):
            yield child
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                continue
        if isinstance(child, ast.stmt | ast.excepthandler | ast.match_case):
            yield from statements(child)


def definitions(node: ast.AST, prefix: str = "") -> Iterator[tuple[str, Definition]]:
    """Include definitions inside branches and retain the enclosing scopes."""
    for child in statements(node):
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            name = prefix + child.name
            yield name, child
            yield from definitions(child, name + ".")
