"""Count executable lines and branch exits by the owner of the source."""

from collections.abc import Mapping
from dataclasses import dataclass

from ._records import Breach
from ._rules import LIMITS

_FLOOR = LIMITS["tests.floor"]
_DIFF = LIMITS["tests.diff-coverage"]


@dataclass(frozen=True)
class Coverage:
    """Possible and observed sites in one file across all suites."""

    lines: frozenset[int]
    executed: frozenset[int]
    branches: frozenset[tuple[int, int]] = frozenset()
    taken: frozenset[tuple[int, int]] = frozenset()


def _share(counts: list[tuple[int, int]]) -> int:
    total = sum(size for size, _ in counts)
    return 100 * sum(hit for _, hit in counts) // total if total else 100


def _counts[T](sites: frozenset[T], hits: frozenset[T]) -> tuple[int, int]:
    return len(sites), len(sites & hits)


def coverage_rows(
    unit: str,
    files: list[str],
    coverage: Mapping[str, Coverage],
    changed: Mapping[str, frozenset[int]] | None,
) -> tuple[dict[str, int | None], list[Breach]]:
    """Only matching executable sites count, even in a diff with deleted lines."""
    values: dict[str, int | None] = dict.fromkeys(
        ("line_coverage", "branch_coverage", "diff_coverage")
    )
    missing = sorted(path for path in files if path not in coverage)
    if missing:
        problems = [
            Breach(
                "tests.failed",
                unit,
                path,
                "",
                None,
                None,
                f"{path} Include the owned file in the coverage report for {unit}.",
            )
            for path in missing
        ]
        return values, problems
    rows = [coverage[path] for path in files]
    values["line_coverage"] = _share([_counts(row.lines, row.executed) for row in rows])
    values["branch_coverage"] = _share(
        [_counts(row.branches, row.taken) for row in rows]
    )
    if changed is not None:
        values["diff_coverage"] = _share(
            [
                _counts(
                    coverage[p].lines & changed.get(p, frozenset()),
                    coverage[p].executed,
                )
                for p in files
            ]
        )
    return values, _thresholds(unit, values)


def _thresholds(unit: str, values: Mapping[str, int | None]) -> list[Breach]:
    problems = []
    for field, check, symbol, minimum in (
        ("line_coverage", "tests.floor", "lines", _FLOOR),
        ("branch_coverage", "tests.floor", "branches", _FLOOR),
        ("diff_coverage", "tests.diff-coverage", "lines", _DIFF),
    ):
        value = values[field]
        if value is not None and value < minimum:
            label = "changed lines" if check == "tests.diff-coverage" else symbol
            text = f"Cover {minimum}% of {unit}'s {label} or more. Measured {value}%."
            problems.append(Breach(check, unit, "", symbol, value, minimum, text))
    return problems
