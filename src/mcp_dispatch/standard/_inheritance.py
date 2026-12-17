"""Follow local Python bases without importing the project."""

import ast
import builtins
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from importlib.util import resolve_name

from ._records import Breach
from ._rules import LIMITS
from ._source import Source, statements

_LIMIT = LIMITS["size.inheritance"]


def import_names(node: ast.Import | ast.ImportFrom, package: str) -> dict[str, str]:
    if isinstance(node, ast.Import):
        bindings = {}
        for item in node.names:
            name = item.asname or item.name.split(".")[0]
            bindings[name] = item.name if item.asname else name
        return bindings
    try:
        owner = resolve_name("." * node.level + (node.module or ""), package)
    except ImportError:
        return {}
    return {i.asname or i.name: f"{owner}.{i.name}" for i in node.names}


def _reference(expr: ast.expr, names: Mapping[str, str]) -> str:
    while isinstance(expr, ast.Subscript):
        expr = expr.value
    suffix = []
    while isinstance(expr, ast.Attribute):
        suffix.append(expr.attr)
        expr = expr.value
    if isinstance(expr, ast.Name) and expr.id in names:
        return ".".join([names[expr.id], *reversed(suffix)])
    return ""


type Classes = dict[str, tuple[ast.ClassDef, str, tuple[str, ...]]]


def _assign(node: ast.Assign | ast.AnnAssign, names: dict[str, str]) -> None:
    if node.value is None:
        return
    binding = _reference(node.value, names)
    for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
        if isinstance(target, ast.Name):
            names[target.id] = binding


def _scope(scope: ast.AST, enclosing: dict[str, str]) -> dict[str, str]:
    names = enclosing.copy()
    if isinstance(scope, ast.FunctionDef | ast.AsyncFunctionDef):
        args = scope.args
        for arg in (
            *args.posonlyargs,
            *args.args,
            *args.kwonlyargs,
            args.vararg,
            args.kwarg,
        ):
            if arg:
                names.pop(arg.arg, None)
    return names


def _classes(module: str, source: Source, exports: dict[str, str]) -> Classes:
    """Capture each base before rebinding the class name in its scope."""
    package = (
        module if source.file.endswith("/__init__.py") else module.rpartition(".")[0]
    )
    found: Classes = {}

    def visit(scope: ast.AST, prefix: str, enclosing: dict[str, str]) -> dict[str, str]:
        names = _scope(scope, enclosing)
        # A nested class or method body cannot see the outer class's namespace.
        outer = enclosing if isinstance(scope, ast.ClassDef) else names
        for node in statements(scope):
            if isinstance(node, ast.Import | ast.ImportFrom):
                names.update(import_names(node, package))
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                _assign(node, names)
            elif isinstance(node, ast.ClassDef):
                name = prefix + node.name
                key = f"{module}@{node.lineno}"
                found[key] = (
                    node,
                    name,
                    tuple(_reference(b, names) for b in node.bases),
                )
                members = visit(node, name + ".", outer)
                for member, value in members.items():
                    if outer.get(member) != value:
                        exports[f"{key}.{member}"] = value
                names[node.name] = key
            elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                names.pop(node.name, None)
                visit(node, prefix + node.name + ".", outer)
        return names

    for name, binding in visit(source.tree, "", {}).items():
        exports[f"{module}.{name}"] = binding
    return found


def _resolve(path: str, aliases: Mapping[str, str]) -> str:
    """Follow imports of a class or a containing module, including reexports."""
    seen = set()
    while True:
        key = path
        while key and key not in aliases:
            key = key.rpartition(".")[0]
        if not key or key in seen:
            return path
        seen.add(key)
        path = aliases[key] + path[len(key) :]


@dataclass(frozen=True)
class LocalClass:
    module: str
    name: str
    parents: tuple[ast.ClassDef, ...]


def class_graph(sources: Mapping[str, Source]) -> dict[ast.ClassDef, LocalClass]:
    """Keep local bases in declaration order for both depth and public members."""
    classes = {}
    aliases: dict[str, str] = {}
    for module, source in sources.items():
        for key, (node, name, bases) in _classes(module, source, aliases).items():
            classes[key] = (node, module, name, bases)
    graph = {}
    for node, module, name, bases in classes.values():
        resolved = (_resolve(base, aliases) for base in bases)
        parents = tuple(classes[key][0] for key in resolved if key in classes)
        graph[node] = LocalClass(module, name, parents)
    return graph


def binding_counts(tree: ast.Module) -> Counter[str]:
    """Count even conditional imports, unpacking and pattern captures."""
    counts: Counter[str] = Counter()
    for node in ast.walk(tree):
        match node:
            case (
                ast.Name(id=target, ctx=ast.Store() | ast.Del())
                | ast.MatchMapping(rest=target)
                | ast.MatchAs(name=target)
                | ast.MatchStar(name=target)
                | ast.ExceptHandler(name=target)
                | ast.ClassDef(name=target)
                | ast.FunctionDef(name=target)
                | ast.AsyncFunctionDef(name=target)
            ) if target:
                counts[target] += 1
            case ast.alias():
                counts[node.asname or node.name.partition(".")[0]] += 1
            case ast.Global(names=names) | ast.Nonlocal(names=names):
                counts.update(names)
    return counts


type _Sources = Mapping[str, Source]


def _origin(
    source: Source, module: str, name: str, before: int | None
) -> ast.ClassDef | str | None:
    """Accept just one direct declaration in effect before the class statement."""
    names_written = binding_counts(source.tree)
    if names_written["*"]:
        return None
    writes = names_written[name]
    if not writes and before and isinstance(vars(builtins).get(name), type):
        return ""
    if writes != 1:
        return None
    package = (
        module if source.file.endswith("/__init__.py") else module.rpartition(".")[0]
    )
    for node in source.tree.body:
        if before and node.lineno >= before:
            break
        if isinstance(node, ast.ClassDef) and node.name == name:
            return node
        if isinstance(node, ast.Import | ast.ImportFrom):
            if name in (names := import_names(node, package)):
                return names[name]
    return None


def _parent(
    sources: _Sources, module: str, node: ast.ClassDef, expr: ast.expr
) -> ast.ClassDef | str | None:
    """Follow only direct, unambiguous parents and local class re-exports."""
    root = expr
    while isinstance(root, ast.Attribute):
        root = root.value
    if not isinstance(root, ast.Name):
        return None
    bound = _origin(sources[module], module, root.id, node.lineno)
    if isinstance(bound, str) and bound.partition(".")[0] not in sources:
        return bound if bound or expr is root else None
    if expr is not root:
        return None
    seen: set[str] = set()
    while isinstance(bound, str):
        owner, _, name = bound.rpartition(".")
        if bound in seen or owner not in sources:
            return None
        seen.add(bound)
        bound = _origin(sources[owner], owner, name, None)
    return bound


def complete_bases(
    node: ast.ClassDef, graph: Mapping[ast.ClassDef, LocalClass], sources: _Sources
) -> bool:
    """Compare every base in the inventory graph with its prior binding."""
    pending = [node]
    seen = set()
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        info = graph[parent]
        bases = [_parent(sources, info.module, parent, b) for b in parent.bases]
        if None in bases:
            return False
        if tuple(b for b in bases if isinstance(b, ast.ClassDef)) != info.parents:
            return False
        pending.extend(info.parents)
    return True


def _depths(graph: Mapping[ast.ClassDef, LocalClass]) -> dict[ast.ClassDef, int]:
    order = TopologicalSorter({node: info.parents for node, info in graph.items()})
    depths: dict[ast.ClassDef, int] = {}
    try:
        order.prepare()
    except CycleError:
        # A cycle cannot have a finite depth. Independent classes still count.
        pass
    while order.is_active():
        batch = order.get_ready()
        for node in batch:
            depths[node] = max((depths[p] + 1 for p in graph[node].parents), default=0)
        order.done(*batch)
    return depths


def inheritance(sources: Mapping[str, Source]) -> list[Breach]:
    """Report each class whose longest local base chain exceeds the limit."""
    graph = class_graph(sources)
    depths = _depths(graph)
    issues = []
    for node, info in graph.items():
        depth = depths.get(node)
        if depth is not None and depth <= _LIMIT:
            continue
        source, name = sources[info.module], info.name
        change = (
            f"Reduce the {depth} local ancestors of {name} to {_LIMIT} or fewer."
            if depth is not None
            else f"Break the inheritance cycle affecting {name}."
        )
        issues.append(
            Breach(
                "size.inheritance",
                source.unit,
                source.file,
                name,
                depth,
                _LIMIT,
                f"{source.file} {change}",
            )
        )
    return issues
