"""Resolve declared selections against the complete project inventory."""

from collections.abc import Mapping
from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import TypeGuard

from ._records import Breach

_FIELDS = {"sources", "tests", "exports", "requires"}
_KEYS = {"layers", "integration", "units", "legacy"}


@dataclass(frozen=True)
class Unit:
    sources: tuple[str, ...]
    tests: tuple[str, ...]
    exports: tuple[str, ...]
    requires: tuple[str, ...]


@dataclass(frozen=True)
class Layout:
    sources: Mapping[str, str]
    tests: Mapping[str, str | None]
    units: Mapping[str, Unit]
    levels: tuple[tuple[str, ...], ...] | None
    breaches: tuple[Breach, ...]


def strings(value: object) -> TypeGuard[list[str]]:
    return isinstance(value, list) and all(isinstance(s, str) and s for s in value)


def fault(key: str, detail: str, unit: str | None = None) -> Breach:
    return Breach(
        "form.parse",
        unit,
        "pyproject.toml",
        key,
        None,
        None,
        f"pyproject.toml [tool.mcp-dispatch.standard] {key} {detail}",
    )


def _units(value: object, issues: list[Breach]) -> dict[str, Unit]:
    if not isinstance(value, dict) or not value:
        issues.append(fault("units", "Declare a nonempty table of units."))
        return {}
    result = {}
    for name, spec in value.items():
        if not name or not isinstance(spec, dict) or spec.keys() != _FIELDS:
            issues.append(
                fault(f"units.{name}", "Supply sources, tests, exports and requires.")
            )
        elif not all(strings(items) for items in spec.values()):
            issues.append(fault(f"units.{name}", "Use lists of nonempty strings."))
        else:
            result[name] = Unit(
                *(tuple(spec[k]) for k in ("sources", "tests", "exports", "requires"))
            )
    return result


def normalized(path: str) -> str | None:
    parts = PurePosixPath(path)
    if not parts.parts or parts.is_absolute() or ".." in parts.parts or "\\" in path:
        return None
    return str(parts)


def _assign(
    paths: frozenset[str],
    selections: Mapping[str | None, tuple[str, ...]],
    issues: list[Breach],
    default: str | None = None,
) -> dict[str, str | None]:
    chosen: dict[str, str | None] = {}
    for owner, patterns in selections.items():
        for path in patterns:
            prefix = normalized(path)
            matches = [
                p
                for p in paths
                if prefix and (p == prefix or p.startswith(prefix + "/"))
            ]
            if not matches:
                issues.append(
                    fault(path, "Select an existing path inside the project.", owner)
                )
            for file in sorted(matches):
                if file in chosen:
                    msg = f"{file} Remove the overlapping selection."
                    issues.append(
                        Breach("form.parse", owner, file, "units", None, None, msg)
                    )
                chosen[file] = owner
    for missing in sorted(paths - chosen.keys()):
        if default is not None:
            chosen[missing] = default
            continue
        issues.append(
            Breach(
                "form.parse",
                None,
                missing,
                "units",
                None,
                None,
                f"{missing} Assign this file to a unit.",
            )
        )
    return chosen


def _dependencies(
    units: Mapping[str, Unit],
    modules: Mapping[str, str],
    sources: Mapping[str, str],
    issues: list[Breach],
) -> None:
    edges = {}
    for name, unit in units.items():
        for module in unit.exports:
            path = modules.get(module)
            if (
                not path
                or sources.get(path) != name
                or any(x.startswith("_") for x in module.split("."))
            ):
                issues.append(
                    fault(module, "Export a public module owned by this unit.", name)
                )
        edges[name] = unit.requires
        for other in unit.requires:
            if other not in units:
                issues.append(fault(other, "Require a declared unit.", name))
    try:
        TopologicalSorter(edges).prepare()
    except CycleError as error:
        issues.append(
            fault("units", "Break the dependency cycle " + " -> ".join(error.args[1]))
        )


def _levels(value: object, issues: list[Breach]) -> tuple[tuple[str, ...], ...] | None:
    if isinstance(value, list) and all(strings(level) for level in value):
        return tuple(tuple(level) for level in value)
    issues.append(fault("layers", "List layers as lists of module names."))
    return None


def assign(
    distribution: str,
    options: Mapping[str, object],
    modules: Mapping[str, str],
    tests: frozenset[str],
) -> Layout:
    """Assign all paths, including root initializers and shared test cases."""
    issues = [
        fault(key, "Remove this unknown key.") for key in sorted(options.keys() - _KEYS)
    ]
    shared = options.get("integration", [])
    if not strings(shared):
        issues.append(fault("integration", "List shared test paths."))
        shared = []
    paths = frozenset(modules.values())
    if "units" in options:
        units = _units(options["units"], issues)
        selection: dict[str | None, tuple[str, ...]] = {
            n: spec.sources for n, spec in units.items()
        }
        selected = _assign(paths, selection, issues)
        sources = {p: n for p, n in selected.items() if n is not None}
        groups: dict[str | None, tuple[str, ...]] = {
            n: u.tests for n, u in units.items()
        }
        groups[None] = tuple(shared)
        owners = _assign(tests, groups, issues)
        _dependencies(units, modules, sources, issues)
    else:
        sources = dict.fromkeys(paths, distribution)
        owners = _assign(tests, {None: tuple(shared)}, issues, default=distribution)
        integration = {p for p, owner in owners.items() if owner is None}
        units = {
            distribution: Unit(
                tuple(sorted(paths)), tuple(sorted(tests - integration)), (), ()
            )
        }
    return Layout(
        MappingProxyType(sources),
        MappingProxyType(owners),
        MappingProxyType(units),
        _levels(options.get("layers"), issues),
        tuple(issues),
    )
