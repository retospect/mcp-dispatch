"""Immutable observations from the package checks."""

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
