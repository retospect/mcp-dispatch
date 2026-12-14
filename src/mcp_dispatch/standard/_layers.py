"""Check static imports anywhere in a file against layer and unit declarations."""

import ast
from collections import defaultdict
from collections.abc import Iterator, Mapping
from importlib.util import resolve_name

from ._exports import export_names
from ._owners import Layout
from ._records import Breach
from ._source import Source

type Modules = Mapping[str, Source]


def _order(
    sources: Modules, levels: tuple[tuple[str, ...], ...], issues: list[Breach]
) -> dict[str, int]:
    roots = {mod for mod in sources if "." not in mod}
    prefix = next(iter(roots)) + "." if len(roots) == 1 else ""
    positions: dict[str, list[int]] = defaultdict(list)
    for rank, level in enumerate(levels):
        for name in level:
            positions[prefix + name].append(rank)
    order = dict.fromkeys(roots, -1)
    for mod in sorted((sources.keys() | positions.keys()) - roots):
        source = sources.get(mod)
        if source and len(positions[mod]) == 1:
            order[mod] = positions[mod][0]
        else:
            path, unit = (source.file, source.unit) if source else ("", None)
            correction = "List exactly once" if source else "Remove the unknown module"
            issues.append(
                Breach(
                    "layers.listed",
                    unit,
                    path,
                    mod,
                    None,
                    None,
                    f"{path or 'pyproject.toml'} {correction} {mod} in layers.",
                )
            )
    return order


def _attribute(node: ast.Attribute) -> tuple[str, ...]:
    parts = [node.attr]
    expr = node.value
    while isinstance(expr, ast.Attribute):
        parts.append(expr.attr)
        expr = expr.value
    return (expr.id, *reversed(parts)) if isinstance(expr, ast.Name) else ()


class _Access(ast.NodeVisitor):
    """Resolve attribute chains against the imports visible in this scope."""

    def __init__(self, package: str, sources: Modules) -> None:
        self.package = package
        self.sources = sources
        self.aliases: dict[str, str] = {}
        self.targets: dict[str, set[str]] = defaultdict(set)

    def visit_Import(self, node: ast.Import) -> None:
        for item in node.names:
            self.targets[item.name].add("")
            name = item.name.split(".")[0]
            self.aliases[item.asname or name] = item.name if item.asname else name

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        try:
            owner = resolve_name("." * node.level + (node.module or ""), self.package)
        except ImportError:
            self.targets["." * node.level + (node.module or "")].add("")
            return
        for item in node.names:
            target = owner + "." + item.name
            alias = item.asname or item.name
            if target in self.sources:
                self.targets[target].add("")
                self.aliases[alias] = target
            else:
                self.targets[owner].add(item.name)
                self.aliases.pop(alias, None)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        parts = _attribute(node)
        if not parts:
            self.generic_visit(node)
            return
        owner = self.aliases.get(parts[0], "")
        for member in parts[1:]:
            if owner not in self.sources:
                break
            target = owner + "." + member
            if target not in self.sources:
                self.targets[owner].add(member)
                break
            self.targets[target].add("")
            owner = target

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.aliases.pop(node.id, None)

    def visit_Assign(self, node: ast.Assign) -> None:
        ref = node.value
        name = self.aliases.get(ref.id) if isinstance(ref, ast.Name) else None
        self.visit(ref)
        for target in node.targets:
            self.visit(target)
            if name and isinstance(target, ast.Name):
                self.aliases[target.id] = name

    def _nested(
        self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda | ast.ClassDef
    ) -> None:
        outer = self.aliases
        self.aliases = outer.copy()
        if not isinstance(node, ast.ClassDef):
            for arg in ast.iter_child_nodes(node.args):
                if isinstance(arg, ast.arg):
                    self.aliases.pop(arg.arg, None)
        self.generic_visit(node)
        self.aliases = outer

    visit_FunctionDef = _nested
    visit_AsyncFunctionDef = _nested
    visit_Lambda = _nested
    visit_ClassDef = _nested


def _public(mod: str, names: set[str], target: Source) -> bool:
    if not names - {""}:
        return True
    listed, issues = export_names(mod, target, root="." not in mod)
    return not issues and all(not n.startswith("_") and n in listed for n in names if n)


def _violations(
    mod: str, sources: Modules, layout: Layout, order: Mapping[str, int]
) -> Iterator[str]:
    source = sources[mod]
    package = mod if source.file.endswith("/__init__.py") else mod.rpartition(".")[0]
    access = _Access(package, sources)
    access.visit(source.tree)
    for name, members in access.targets.items():
        target = sources.get(name)
        if not target:
            if name.startswith(".") or name.partition(".")[0] in sources:
                yield name
        elif source.unit == target.unit:
            if mod in order and name in order and order[name] <= order[mod]:
                yield name
        else:
            caller, owner = layout.units.get(source.unit), layout.units.get(target.unit)
            if (
                not caller
                or not owner
                or target.unit not in caller.requires
                or name not in owner.exports
                or not _public(name, members, target)
            ):
                yield name


def layers(sources: Modules, layout: Layout) -> list[Breach]:
    """Collect at most one violation for each importing and imported module."""
    if layout.levels is None:
        return []
    issues: list[Breach] = []
    order = _order(sources, layout.levels, issues)
    for mod, source in sources.items():
        for target in _violations(mod, sources, layout, order):
            text = f"{source.file} {mod} must import {target} through a lower layer or a declared dependency's public exports."
            issues.append(
                Breach(
                    "layers.down", source.unit, source.file, target, None, None, text
                )
            )
    return issues
