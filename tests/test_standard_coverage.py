"""Combine tests across suites and keep source owners separate."""

from mcp_dispatch.standard._measurement import (
    STATIC_ID,
    Case,
    Coverage,
    Result,
    Run,
    measure,
)

RUN = Run((Case(STATIC_ID, None, "static"),), (Result(STATIC_ID, "passed"),), ())


def lines(size: int) -> frozenset[int]:
    return frozenset(range(1, size + 1))


def arcs(size: int) -> frozenset[tuple[int, int]]:
    return frozenset((i, i + 1) for i in lines(size))


def test_coverage_is_weighted_by_site_and_cannot_transfer_between_owners() -> None:
    """Repeated line numbers and branch pairs belong to separate files."""
    sources = {"b.py": ("two", 400), "a.py": ("one", 25), "c.py": ("one", 10)}
    coverage = {
        "a.py": Coverage(lines(20), lines(15), arcs(6), arcs(4)),
        "b.py": Coverage(lines(400), lines(400), arcs(100), arcs(100)),
        "c.py": Coverage(lines(10), lines(10), arcs(4), arcs(4)),
    }
    report = measure(RUN, sources, coverage)
    assert [
        (b.unit, b.check, b.symbol, b.measured, b.limit) for b in report.breaches
    ] == [
        ("one", "tests.floor", "branches", 80, 85),
        ("one", "tests.floor", "lines", 83, 85),
    ]
    assert report.units == (
        dict(
            id="one",
            source_lines=35,
            unit_seconds=0.0,
            total_seconds=0.0,
            line_coverage=83,
            branch_coverage=80,
            diff_coverage=None,
        ),
        dict(
            id="two",
            source_lines=400,
            unit_seconds=0.0,
            total_seconds=0.0,
            line_coverage=100,
            branch_coverage=100,
            diff_coverage=None,
        ),
    )
    assert not report.incomplete


def test_changed_line_coverage_counts_executable_changes_only() -> None:
    """An untouched file cannot mask two missed lines in a ten-line diff."""
    sources = {"a": ("api", 30), "b": ("api", 100), "c": ("core", 100)}
    all_hits = Coverage(lines(100), lines(100))
    coverage = {
        "a": Coverage(lines(20), lines(20) - {9, 10}),
        "b": all_hits,
        "c": all_hits,
    }
    diff = {"a": lines(10) | {50, 51}, "c": lines(100), "deleted": lines(2)}
    report = measure(RUN, sources, coverage, diff)
    (issue,) = report.breaches
    assert (issue.check, issue.unit, issue.measured, issue.limit) == (
        "tests.diff-coverage",
        "api",
        80,
        90,
    )
    assert [r["diff_coverage"] for r in report.units] == [80, 100]


def test_exact_floor_and_diff_thresholds_are_accepted() -> None:
    """The two independent floors and stricter diff limit are inclusive."""
    sources = {"a": ("api", 40)}
    coverage = {"a": Coverage(lines(20), lines(17), arcs(20), arcs(17))}
    report = measure(RUN, sources, coverage, {"a": lines(9) | {20}})
    assert report.breaches == ()
    row = report.units[0]
    assert row["line_coverage"] == row["branch_coverage"] == 85
    assert row["diff_coverage"] == 90


def test_a_file_with_no_measured_test_hits_still_counts_in_the_floor() -> None:
    """Zero denominators pass, untouched executable lines remain uncovered."""
    sources = {"empty": ("a", 0), "unseen": ("b", 20)}
    coverage = {
        "empty": Coverage(frozenset(), frozenset()),
        "unseen": Coverage(lines(8), frozenset()),
    }
    report = measure(RUN, sources, coverage, {})
    (issue,) = report.breaches
    assert (issue.unit, issue.symbol, issue.measured) == ("b", "lines", 0)
    assert report.units[0]["line_coverage"] == 100
    assert all(r["branch_coverage"] == r["diff_coverage"] == 100 for r in report.units)


def test_an_unknown_or_unmeasured_path_cannot_shrink_a_denominator() -> None:
    """Reject missing observations, leaving a fully measured sibling intact."""
    sources = {"a": ("a", 2), "b": ("a", 80), "c": ("c", 1)}
    coverage = {name: Coverage(lines(1), lines(1)) for name in ("a", "c", "extra")}
    report = measure(RUN, sources, coverage, {"b": lines(5)})
    assert [(b.check, b.unit, b.file) for b in report.breaches] == [
        ("tests.failed", None, "extra"),
        ("tests.failed", "a", "b"),
    ]
    assert report.incomplete
    for field in ("line_coverage", "branch_coverage", "diff_coverage"):
        assert report.units[0][field] is None
        assert report.units[1][field] == 100


def test_a_hit_outside_a_possible_site_never_inflates_coverage() -> None:
    """Coverage may see additional sites, especially on an early return."""
    sources = {"a": ("a", 10)}
    coverage = {"a": Coverage(lines(2), frozenset({1, 3}), arcs(2), arcs(3) - arcs(2))}
    report = measure(RUN, sources, coverage, {"a": lines(3)})
    assert report.units[0]["line_coverage"] == report.units[0]["diff_coverage"] == 50
    assert report.units[0]["branch_coverage"] == 0
