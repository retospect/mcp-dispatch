"""Validate a module's export declaration without loading it."""

import ast

from ._records import Breach
from ._source import Source, statements

_MUTATORS = frozenset(
    {
        "append",
        "extend",
        "insert",
        "remove",
        "reverse",
        "sort",
        "clear",
        "pop",
        "__setitem__",
        "__delitem__",
        "__iadd__",
        "__imul__",
    }
)


def _writes(node: ast.stmt) -> bool:
    """Find assignments and direct mutations, including inside expressions."""
    pending: list[ast.AST] = [node]
    while pending:
        part = pending.pop()
        match part:
            case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
                if part.name == "__all__":
                    return True
                pending.extend(part.decorator_list)
                continue
            case ast.Lambda():
                continue
            case ast.Name(id="__all__", ctx=ast.Store() | ast.Del()):
                return True
            case ast.Subscript(
                value=ast.Name(id="__all__"), ctx=ast.Store() | ast.Del()
            ):
                return True
            case ast.Call(
                func=ast.Attribute(value=ast.Name(id="__all__"), attr=method)
            ) if method in _MUTATORS:
                return True
            case ast.alias() if (part.asname or part.name) == "__all__":
                return True
        pending.extend(ast.iter_child_nodes(part))
    return False


_DYNAMIC = frozenset(
    {
        "__all__",
        "__dict__",
        "__getattr__",
        "__setattr__",
        "__delattr__",
        "__class__",
        "f_globals",
        "__dir__",
        "globals",
        "locals",
        "vars",
        "setattr",
        "delattr",
        "exec",
        "eval",
    }
)


def _plain_definition(
    node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef,
) -> bool:
    """Check only the parts that can execute when a definition is imported."""
    if node.decorator_list or node.type_params:
        return False
    if isinstance(node, ast.ClassDef):
        if node.keywords or not all(isinstance(base, ast.Name) for base in node.bases):
            return False
        return all(_plain_statement(stmt, {}) for stmt in statements(node))
    # Defaults and annotations are evaluated at definition time on supported
    # interpreters. The statements of a function run only when called.
    return all(
        isinstance(part, ast.Name | ast.Constant)
        for root in (node.args, node.returns)
        if root is not None
        for part in ast.walk(root)
        if isinstance(part, ast.expr)
    )


def _plain_statement(node: ast.stmt, metadata: dict[str, str]) -> bool:
    """Do not infer absence from arbitrary execution in an initializer."""
    match node:
        case (
            ast.Expr(value=ast.Constant())
            | ast.Pass()
            | ast.Import()
            | ast.ImportFrom()
        ):
            return True
        case ast.Try() | ast.If(test=ast.Name() | ast.Constant()):
            return True  # statements() also checks all branches.
        case ast.FunctionDef() | ast.AsyncFunctionDef() | ast.ClassDef():
            return _plain_definition(node)
        case ast.Assign(targets=[ast.Name()], value=ast.Constant()):
            return True
        case ast.Assign(
            targets=[ast.Name(id=target)],
            value=ast.Call(func=ast.Name(id=func), args=args, keywords=[]),
        ):
            return metadata.get(func) == target and all(
                isinstance(arg, ast.Constant | ast.Name) for arg in args
            )
        case _:
            return False


def undeclared(source: Source) -> bool:
    """Require absence even in attribute, keyword, alias and pattern fields."""
    known = {
        ("importlib.metadata", "version"): "__version__",
        ("pkgutil", "extend_path"): "__path__",
    }
    metadata = {
        item.asname or item.name: target
        for stmt in source.tree.body
        if isinstance(stmt, ast.ImportFrom) and not stmt.level
        for item in stmt.names
        if (target := known.get((stmt.module or "", item.name)))
    }
    if not all(_plain_statement(stmt, metadata) for stmt in statements(source.tree)):
        return False
    return not any(
        isinstance(node, ast.Global)
        or (isinstance(node, ast.alias) and node.name == "*")
        or any(isinstance(v, str) and v in _DYNAMIC for _, v in ast.iter_fields(node))
        for node in ast.walk(source.tree)
    )


def _literal(node: ast.stmt) -> tuple[str, ...] | None:
    match node:
        case (
            ast.Assign(targets=[ast.Name(id="__all__")], value=ast.List(elts=items))
            | ast.AnnAssign(target=ast.Name(id="__all__"), value=ast.List(elts=items))
        ):
            names = []
            for item in items:
                if not isinstance(item, ast.Constant) or not isinstance(
                    item.value, str
                ):
                    return None
                names.append(item.value)
            return tuple(dict.fromkeys(names))
        case _:
            return None


def export_names(
    module: str, source: Source, *, root: bool
) -> tuple[tuple[str, ...], list[Breach]]:
    if not root and any(part.startswith("_") for part in module.split(".")):
        return (), []
    writes = [stmt for stmt in source.tree.body if _writes(stmt)]
    if not root and not writes:
        return (), []
    if len(writes) == 1:
        names = _literal(writes[0])
        if names is not None:
            return names, []
    issue = Breach(
        "doors.literal",
        source.unit,
        source.file,
        "__all__",
        None,
        None,
        f"{source.file} Assign __all__ once in {module} as a literal list of strings.",
    )
    return (), [issue]
