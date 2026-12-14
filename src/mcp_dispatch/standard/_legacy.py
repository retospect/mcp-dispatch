"""Apply the shrinking list after all ordinary checks have reported."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ._owners import fault, normalized, strings
from ._records import Breach

type Key = tuple[str, str]
_ELIGIBLE = {"size.unit", "tests.unit-time", "tests.total-time", "tests.floor"}


@dataclass(frozen=True)
class Rules:
    files: frozenset[str]
    units: frozenset[Key]


@dataclass(frozen=True)
class State:
    rules: Rules
    counts: Mapping[str, int]
    breaches: tuple[Breach, ...]
    configured: bool


@dataclass(frozen=True)
class Decision:
    breaches: tuple[Breach, ...]
    skipped: Mapping[Key, float]


def _units(value: object, issues: list[Breach]) -> frozenset[Key]:
    entries: set[Key] = set()
    if not isinstance(value, dict):
        issues.append(fault("legacy.units", "Map unit names to lists of checks."))
        return frozenset()
    for unit, names in value.items():
        if not unit or not strings(names):
            issues.append(
                fault("legacy.units", "List checks under a nonempty unit name.")
            )
            continue
        for check in names:
            if check not in _ELIGIBLE or (check, unit) in entries:
                issues.append(
                    fault(
                        "legacy.units",
                        f"Remove the ineligible or duplicate {check}.",
                        unit,
                    )
                )
            else:
                entries.add((check, unit))
    return frozenset(entries)


def parse(options: Mapping[str, object]) -> tuple[Rules, tuple[Breach, ...]]:
    value = options.get("legacy", {})
    issues: list[Breach] = []
    files: set[str] = set()
    if not isinstance(value, dict):
        issues.append(fault("legacy", "Supply a table."))
        value = {}
    for key in sorted(value.keys() - {"files", "units"}):
        issues.append(fault("legacy." + key, "Remove this unknown key."))
    paths = value.get("files", [])
    if strings(paths):
        for name in paths:
            path = normalized(name)
            if path is None or path in files:
                issues.append(
                    fault(
                        "legacy.files", f"Remove the invalid or duplicate path {name}."
                    )
                )
            else:
                files.add(path)
    else:
        issues.append(fault("legacy.files", "List source paths."))
    return Rules(frozenset(files), _units(value.get("units", {}), issues)), tuple(
        issues
    )


def _problem(check: str, key: Key, text: str) -> Breach:
    name, owner = key
    path, unit, symbol = ("", owner, name) if owner else (name, None, "")
    where = f"{owner} {name}" if owner else name
    return Breach("legacy." + check, unit, path, symbol, None, None, f"{where} {text}")


def _compare(head: State, base: State, unreadable: frozenset[str]) -> list[Breach]:
    new, old = head.rules, base.rules
    issues = []
    if base.configured:
        extra = {(p, "") for p in new.files - old.files} | (new.units - old.units)
        for key in sorted(extra):
            issues.append(_problem("added", key, "Remove the new exemption."))
    for path in sorted(old.files | new.files):
        if head.counts.get(path, 0) <= base.counts.get(path, 0):
            continue
        if path in new.files or path in unreadable:
            issues.append(
                _problem(
                    "grew", (path, ""), "Repair and delist the growing file together."
                )
            )
    return issues


def _eligible(issue: Breach, base: State | None) -> bool:
    if not (
        issue.check.startswith(("size.", "layers."))
        or issue.check in ("doors.typed", "doors.documented")
    ):
        return False
    if base is None or (not base.configured and issue.check.startswith("layers.")):
        return True
    return any(
        (i.check, i.file, i.symbol) == (issue.check, issue.file, issue.symbol)
        for i in base.breaches
    )


def apply(
    head: State,
    base: State | None,
    *,
    measured: bool = False,
    unreadable: frozenset[str] = frozenset(),
) -> Decision:
    """Retain new defects even when a file already has a legacy entry."""
    remaining = set(head.rules.files)
    result: list[Breach] = []
    skipped: dict[Key, float] = {}
    for issue in head.breaches:
        if (
            issue.file in head.rules.files
            and issue.file in head.counts
            and _eligible(issue, base)
        ):
            remaining.discard(issue.file)
            continue
        key = (issue.check, issue.unit or "")
        if key in head.rules.units and issue.measured is not None:
            skipped[key] = min(skipped.get(key, issue.measured), issue.measured)
        else:
            result.append(issue)
    if base is not None:
        result.extend(_compare(head, base, unreadable))
    stale = {(name, "") for name in remaining}
    stale.update(
        key
        for key in head.rules.units - skipped.keys()
        if measured or key[0] == "size.unit"
    )
    for item in sorted(stale):
        result.append(_problem("stale", item, "Remove the unused legacy entry."))
    return Decision(tuple(result), MappingProxyType(skipped))
