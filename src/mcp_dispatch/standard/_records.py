"""Immutable observations from the package checks."""

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Breach:
    """One failed rule with enough detail to locate and correct it."""

    check: str
    unit: str | None
    file: str
    symbol: str
    measured: float | None
    limit: float | None
    text: str


@dataclass(frozen=True)
class Report:
    """Static and measured observations for one immutable snapshot."""

    standard: str
    base: str | None
    breaches: tuple[Breach, ...]
    findings: tuple[Breach, ...]
    skipped: tuple[Mapping[str, str | float | None], ...]
    changed: Mapping[str, int | bool | tuple[str, ...]] | None
    door_list: tuple[str, ...] | None
    doors: Mapping[str, tuple[str, ...]] | None
    bump: str | None
    units: tuple[Mapping[str, object], ...]
    tests: tuple[Mapping[str, object], ...]
    evidence: Mapping[str, object] | None
