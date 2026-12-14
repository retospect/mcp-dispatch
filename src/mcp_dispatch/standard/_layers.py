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


def _imports(
    mod: str, source: Source, sources: Modules
) -> Iterator[tuple[str, str, str]]:
    package = mod if source.file.endswith("/__init__.py") else mod.rpartition(".")[0]
    for node in ast.walk(source.tree):
        if isinstance(node, ast.Import):
            for item in node.names:
                yield item.name, "", item.asname or item.name
        elif isinstance(node, ast.ImportFrom):
            try:
                owner = resolve_name("." * node.level + (node.module or ""), package)
            except ImportError:
                yield "." * node.level + (node.module or ""), "", ""
                continue
            for item in node.names:
                name = owner + "." + item.name
                if name in sources:
                    yield name, "", item.asname or item.name
                else:
                    yield owner, item.name, ""


def _uses(mod: str, sources: Modules) -> Iterator[tuple[str, str]]:
    source = sources[mod]
    aliases: dict[str, set[str]] = defaultdict(set)
    for target, name, alias in _imports(mod, source, sources):
        yield target, name
        if alias and target in sources:
            aliases[alias].add(target)
    for node in ast.walk(source.tree):
        if not isinstance(node, ast.Attribute):
            continue
        parts = _attribute(node)
        for i in range(1, len(parts)):
            for owner in aliases.get(".".join(parts[:i]), ()):
                nested = owner + "." + parts[i]
                if nested in sources:
                    yield nested, ""
                else:
                    yield owner, parts[i]


def _public(mod: str, names: set[str], target: Source) -> bool:
    if not names - {""}:
        return True
    listed, issues = export_names(mod, target, root="." not in mod)
    return not issues and all(not n.startswith("_") and n in listed for n in names if n)


def _violations(
    mod: str, sources: Modules, layout: Layout, order: Mapping[str, int]
) -> Iterator[str]:
    source = sources[mod]
    targets: dict[str, set[str]] = defaultdict(set)
    for name, member in _uses(mod, sources):
        targets[name].add(member)
    for name, members in targets.items():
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
