"""Render public rows from parsed definitions, without evaluating annotations."""

import ast
import json

type Function = ast.FunctionDef | ast.AsyncFunctionDef


def row(key: str, value: str) -> str:
    return f"{key} = {json.dumps(value, ensure_ascii=False)}"


def signature(node: Function, *, method: bool = False) -> str:
    prefix = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    if method:
        for decorator in node.decorator_list:
            label = ast.unparse(decorator).removeprefix("builtins.")
            if label in ("classmethod", "staticmethod", "property"):
                prefix = f"{label} {prefix}"
                break
    result = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix}({ast.unparse(node.args)}){result}"


def untyped(node: Function) -> bool:
    args = node.args
    params = (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg)
    return node.returns is None or any(
        p.annotation is None for p in params if p and p.arg not in {"self", "cls"}
    )


def class_header(node: ast.ClassDef) -> str:
    bases = ", ".join(ast.unparse(b) for b in (*node.bases, *node.keywords))
    return f"class({bases})"


def _literal(value: ast.expr) -> bool:
    match value:
        case ast.Constant(value=constant):
            return constant is None or isinstance(constant, str | int | float | complex)
        case ast.UnaryOp(op=ast.UAdd() | ast.USub(), operand=ast.Constant(value=n)):
            return isinstance(n, int | float | complex) and not isinstance(n, bool)
        case ast.List(elts=items) | ast.Tuple(elts=items):
            return all(_literal(item) for item in items)
        case ast.Dict(keys=keys, values=items):
            return all(item is not None and _literal(item) for item in (*keys, *items))
        case _:
            return False


def assigned(node: ast.Assign | ast.AnnAssign) -> str:
    if node.value and _literal(node.value):
        return ast.unparse(node.value)
    return ast.unparse(node.annotation) if isinstance(node, ast.AnnAssign) else ""
