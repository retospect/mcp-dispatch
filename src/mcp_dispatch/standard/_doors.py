"""Read the public Python and command surfaces without importing candidate code."""

import ast
import builtins
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ._door_values import assigned, class_header, row, signature, untyped
from ._exports import export_names
from ._inheritance import LocalClass, base_name, class_graph, import_names
from ._records import Breach
from ._source import Source, statements


@dataclass(frozen=True)
class Inventory:
    """An incomplete read has no usable rows or public exemptions."""

    rows: tuple[str, ...] | None
    public: Mapping[str, frozenset[ast.stmt]]
    breaches: tuple[Breach, ...]


@dataclass(frozen=True)
class _Import:
    target: str
    owner: str


type Binding = ast.stmt | _Import | str
type Index = Mapping[str, Mapping[str, Binding]]
type Sources = Mapping[str, Source]
type Graph = Mapping[ast.ClassDef, LocalClass]
type Promise = tuple[str, str, str, ast.stmt | str, bool]


def _bindings(node: ast.stmt, package: str) -> Iterator[tuple[str, Binding]]:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        yield node.name, node
    elif isinstance(node, ast.Assign | ast.AnnAssign):
        for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
            if isinstance(target, ast.Name):
                yield target.id, node
    elif isinstance(node, ast.Import | ast.ImportFrom):
        for name, path in import_names(node, package).items():
            owner = path if isinstance(node, ast.Import) else path.rpartition(".")[0]
            yield name, _Import(path, owner)
    elif isinstance(node, ast.TypeAlias):
        yield node.name.id, ""


def _index(module: str, source: Source) -> dict[str, Binding]:
    package = (
        module if source.file.endswith("/__init__.py") else module.rpartition(".")[0]
    )
    direct = set(source.tree.body)
    names: dict[str, Binding] = {}
    for node in statements(source.tree):
        if isinstance(node, ast.Delete):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.pop(target.id, None)
        for name, binding in _bindings(node, package):
            names[name] = binding if node in direct else ""
    return names


def _imported(
    index: Index, binding: _Import, module: str, name: str
) -> tuple[str, str] | str:
    """Distinguish a module import from an explicit package re-export."""
    if binding.owner.split(".")[0] not in index:
        return f"from {binding.owner}"
    owner, _, target = binding.target.rpartition(".")
    explicit = target in index.get(owner, {}) and (owner, target) != (module, name)
    if binding.target in index and (binding.target == binding.owner or not explicit):
        return "module"
    return owner, target


def _shadowed(index: Index, binding: _Import) -> bool:
    """An aliased dotted import can read an attribute rebound by a package."""
    path = binding.target
    while "." in path:
        path, _, name = path.rpartition(".")
        parent = index.get(path, {})
        if "*" in parent or "__getattr__" in parent:
            return True
        if name in parent and parent[name] != binding:
            return True
    return False


def _ambiguous(index: Index, binding: Binding) -> bool:
    """Private status cannot be proved through a computed binding or star."""
    if isinstance(binding, ast.Assign | ast.AnnAssign):
        return not isinstance(binding.value, ast.Constant)
    if isinstance(binding, _Import):
        if binding.owner == binding.target and _shadowed(index, binding):
            return True
        owner = index.get(binding.owner, {})
        return "*" in owner or "__getattr__" in owner
    return binding == ""


def _lookup(
    index: Index, module: str, name: str, *, possible: _Import | None = None
) -> tuple[str, str, ast.stmt | str] | None:
    seen = set()
    binding = possible if possible is not None else index.get(module, {}).get(name)
    while binding is not None and (module, name) not in seen:
        seen.add((module, name))
        if possible is not None and _ambiguous(index, binding):
            return None
        if not isinstance(binding, _Import):
            return module, name, binding
        ref = _imported(index, binding, module, name)
        if isinstance(ref, str):
            return module, name, ref
        module, name = ref
        binding = index.get(module, {}).get(name)
    return None


def _resolve(
    index: Index, module: str, name: str
) -> tuple[str, str, ast.stmt | str] | None:
    outer, *members = name.split(".")
    result = _lookup(index, module, outer)
    for member in members:
        if result is None:
            return None
        origin, parent, node = result
        if not isinstance(node, ast.ClassDef):
            return None
        nested = _class_bindings(node).get(member)
        if not isinstance(nested, ast.ClassDef):
            return None
        result = origin, f"{parent}.{member}", nested
    return result


def _class_bindings(owner: ast.ClassDef) -> dict[str, Binding]:
    return {
        name: binding for child in owner.body for name, binding in _bindings(child, "")
    }


def _members(
    node: ast.ClassDef, graph: Graph
) -> Iterator[tuple[str, str, str, ast.stmt]]:
    """Yield the nearest declaration of each method and annotated field."""
    pending = deque([node])
    visited = set()
    seen = set()
    while pending:
        owner = pending.popleft()
        if owner in visited:
            continue
        visited.add(owner)
        info = graph[owner]
        pending.extend(info.parents)
        for name, child in _class_bindings(owner).items():
            if name in seen:
                continue
            # Even a non-public assignment hides an inherited method.
            seen.add(name)
            if isinstance(child, ast.AnnAssign) or (
                isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                and (not name.startswith("_") or name == "__init__")
            ):
                yield name, info.module, f"{info.name}.{name}", child


def _possible(root: str, source: Source, index: Index) -> Iterator[ast.stmt | None]:
    """Consider even bindings inside branches of an undeclared initializer."""
    for stmt in statements(source.tree):
        for name, binding in _bindings(stmt, root):
            if isinstance(binding, ast.stmt):
                yield binding
            elif isinstance(binding, _Import):
                result = _lookup(index, root, name, possible=binding)
                if result is None:
                    yield None
                elif isinstance(result[2], ast.stmt):
                    yield result[2]


def _outside(
    expr: ast.expr, reference: str, module: str, index: Index, sources: Sources
) -> bool:
    """An unshadowed external parent contributes no methods from listed files."""
    name = base_name(expr, sources[module].tree)
    names = index[module]
    if name is None or "*" in names:
        return False
    if reference:
        root = reference.partition(".")[0].partition("@")[0]
        binding = names.get(name)
        return (
            bool(root)
            and root not in index
            and isinstance(binding, _Import)
            and binding.owner.partition(".")[0] == root
        )
    return (
        isinstance(expr, ast.Name)
        and name not in names
        and isinstance(vars(builtins).get(name), type)
    )


def _complete_bases(
    node: ast.ClassDef, graph: Graph, index: Index, sources: Sources
) -> bool:
    """Missing bases may expose methods attributed to other listed files."""
    pending = [node]
    seen = set()
    while pending:
        parent = pending.pop()
        if parent in seen:
            continue
        seen.add(parent)
        info = graph[parent]
        if not all(
            _outside(expr, key, info.module, index, sources)
            for expr, key in info.unresolved
        ):
            return False
        pending.extend(info.parents)
    return True


def possible_exports(
    sources: Sources, roots: frozenset[str]
) -> frozenset[ast.stmt] | None:
    """Exclude uncertain forwarders without ever making them public rows."""
    index = {name: _index(name, src) for name, src in sources.items()}
    graph = class_graph(sources)
    possible: set[ast.stmt] = set()
    for root in sorted(roots):
        for node in _possible(root, sources[root], index):
            if node is None:
                return None
            possible.add(node)
            if isinstance(node, ast.ClassDef):
                if not _complete_bases(node, graph, index, sources):
                    return None
                possible.update(child for *_, child in _members(node, graph))
    return frozenset(possible)


def _value(node: ast.stmt | str, method: bool) -> str:
    if isinstance(node, str):
        return node
    if isinstance(node, ast.ClassDef):
        return class_header(node)
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return signature(node, method=method)
    if isinstance(node, ast.AnnAssign) and method:
        return ast.unparse(node.annotation)
    assert isinstance(node, ast.Assign | ast.AnnAssign)
    return assigned(node)


def _quality(source: Source, name: str, node: ast.stmt | str) -> Iterator[Breach]:
    if not isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
        return
    if node.name != "__init__" and not ast.get_docstring(node):
        yield Breach(
            "doors.documented",
            source.unit,
            source.file,
            name,
            None,
            None,
            f"{source.file} Add a docstring to {name}.",
        )
    if not isinstance(node, ast.ClassDef) and untyped(node):
        yield Breach(
            "doors.typed",
            source.unit,
            source.file,
            name,
            None,
            None,
            f"{source.file} Annotate the parameters and return value of {name}.",
        )


def _exports(
    sources: Sources, roots: frozenset[str], errors: list[Breach]
) -> set[tuple[str, str]]:
    wanted: set[tuple[str, str]] = set()
    for root in sorted(roots):
        source = sources.get(root)
        if source is None or not source.file.endswith("/__init__.py"):
            path = root.replace(".", "/") + "/__init__.py"
            errors.append(
                Breach(
                    "form.layout",
                    None,
                    path,
                    "",
                    None,
                    None,
                    f"Provide the import root {path}.",
                )
            )
    for module, source in sources.items():
        names, issues = export_names(module, source, root=module in roots)
        errors.extend(issues)
        for name in names:
            if "." in name:
                errors.append(
                    Breach(
                        "doors.literal",
                        source.unit,
                        source.file,
                        name,
                        None,
                        None,
                        f"{source.file} Export a module name in place of {name}.",
                    )
                )
            else:
                wanted.add((module, name))
    return wanted


def _read(
    index: Index,
    wanted: set[tuple[str, str]],
    sources: Sources,
    errors: list[Breach],
    graph: Graph,
) -> Iterator[Promise]:
    for module, name in sorted(wanted):
        result = _resolve(index, module, name)
        if result is None:
            source = sources[module]
            errors.append(
                Breach(
                    "doors.literal",
                    source.unit,
                    source.file,
                    name,
                    None,
                    None,
                    f"{source.file} Define or import the listed name {name}.",
                )
            )
            continue
        origin, local, node = result
        key = f"names:{module}.{name}"
        yield key, origin, local, node, False
        if isinstance(node, ast.ClassDef):
            for member, origin, local, child in _members(node, graph):
                yield f"{key}.{member}", origin, local, child, True


def inventory(
    sources: Sources,
    *,
    roots: frozenset[str],
    scripts: Mapping[str, str] | None = None,
    entry_points: Mapping[str, Mapping[str, str]] | None = None,
) -> Inventory:
    """Read parsed sources plus the validated project scripts and entry points."""
    index = {name: _index(name, src) for name, src in sources.items()}
    errors: list[Breach] = []
    wanted = _exports(sources, roots, errors)
    rows = [row(f"scripts:{name}", target) for name, target in (scripts or {}).items()]
    for group, entries in (entry_points or {}).items():
        for label, target in entries.items():
            rows.append(row(f"entry-points:{group}:{label}", target))
            mod, _, member = target.split("[", 1)[0].strip().partition(":")
            entry = _resolve(index, mod, member)
            if entry and isinstance(entry[2], ast.ClassDef):
                wanted.add((mod, member))
    found = list(_read(index, wanted, sources, errors, class_graph(sources)))
    if errors:
        return Inventory(None, MappingProxyType({}), tuple(errors))
    return _render(sources, rows, found)


def _render(sources: Sources, rows: list[str], found: list[Promise]) -> Inventory:
    public: dict[str, set[ast.stmt]] = {module: set() for module in sources}
    errors: list[Breach] = []
    seen = set()
    for key, module, name, node, method in found:
        if key in seen:
            src = sources[module]
            issue = Breach(
                "doors.literal",
                src.unit,
                src.file,
                name,
                None,
                None,
                f"{src.file} Resolve the conflicting declarations of {key}.",
            )
            return Inventory(None, MappingProxyType({}), (issue,))
        seen.add(key)
        try:
            rows.append(row(key, _value(node, method)))
        except RecursionError:
            src = sources[module]
            issue = Breach(
                "doors.literal",
                src.unit,
                src.file,
                name,
                None,
                None,
                f"{src.file} Simplify the nested expression in {name} so its API can be read.",
            )
            return Inventory(None, MappingProxyType({}), (issue,))
        if isinstance(node, ast.stmt) and node not in public[module]:
            public[module].add(node)
            errors.extend(_quality(sources[module], name, node))
    frozen = MappingProxyType({k: frozenset(v) for k, v in public.items()})
    return Inventory(tuple(sorted(rows)), frozen, tuple(errors))


def changes(base: Inventory, head: Inventory) -> Mapping[str, tuple[str, ...]] | None:
    """Compare complete inventories, keeping the previous row for removals."""
    if base.rows is None or head.rows is None:
        return None
    old = {item.partition(" = ")[0]: item for item in base.rows}
    new = {item.partition(" = ")[0]: item for item in head.rows}
    return MappingProxyType(
        {
            "added": tuple(value for key, value in new.items() if key not in old),
            "removed": tuple(value for key, value in old.items() if key not in new),
            "changed": tuple(
                value for key, value in new.items() if key in old and old[key] != value
            ),
        }
    )
