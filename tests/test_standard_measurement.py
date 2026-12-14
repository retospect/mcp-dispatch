"""The inventory, clocks and results describe the same measured input."""

from dataclasses import FrozenInstanceError, replace
from types import MappingProxyType

import pytest

from mcp_dispatch.standard._measurement import (
    STATIC_ID,
    Case,
    Coverage,
    Measurement,
    Result,
    Run,
    Suite,
    measure,
    remaining,
)

STATIC = Case(STATIC_ID, None, "static")
A = Case("tests/test_alpha.py::test_it_works[x]", "alpha", "unit")
B = Case("tests/test_beta.py::test_it_works[y]", "beta", "unit")
C = Case("tests/test_service.py::test_connect", "alpha", "contract")
SHARED = Case("tests/test_together.py::test_both", None, "integration")
STATIC_PASS = Result(STATIC.id, "passed", call=45)
SOURCES = {"src/b.py": ("beta", 3), "src/a.py": ("alpha", 1)}
HITS = {path: Coverage(frozenset({1}), frozenset({1})) for path in SOURCES}


def evaluate(
    cases: tuple[Case, ...],
    results: tuple[Result, ...],
    suites: tuple[Suite, ...],
) -> Measurement:
    run = Run((*cases, STATIC), (STATIC_PASS, *results), suites)
    return measure(run, SOURCES, HITS)


def test_the_static_test_is_reserved_once_and_excluded_from_all_unit_clocks() -> None:
    """Static work cannot spend a unit budget or escape the failure check."""
    measurement = evaluate((), (), ())
    assert not measurement.breaches
    assert measurement.tests == (
        dict(
            id=STATIC.id,
            unit=None,
            suite="static",
            duration=45,
            outcome="passed",
            reason=None,
        ),
    )
    assert all(unit["total_seconds"] == 0 for unit in measurement.units)
    for result in ("error", "skipped"):
        run = Run((STATIC,), (Result(STATIC.id, result, call=90),), ())
        (failure,) = measure(run, SOURCES, HITS).breaches
        assert (failure.check, failure.symbol, failure.unit) == (
            "tests.failed",
            STATIC.id,
            None,
        )


def test_a_supplied_static_result_does_not_replace_the_reserved_case() -> None:
    """No missing inventory, even when a result has the expected name."""
    for run in (Run((), (), ()), Run((), (STATIC_PASS,), ()), Run((STATIC,), (), ())):
        report = measure(run, SOURCES, HITS)
        assert [row["outcome"] for row in report.tests] == ["missing"]
        assert [b.symbol for b in report.breaches] == [STATIC.id]
        assert report.incomplete


def test_the_per_test_limit_includes_setup_and_teardown_only_for_unit_tests() -> None:
    """Equal durations in contract, static and integration suites are exempt."""
    cases = SHARED, C, A, B
    results = tuple(Result(c.id, "passed", 0.3, 0.6, 0.3) for c in cases)
    suites = tuple(Suite(c.unit, c.suite, 5) for c in cases)
    report = evaluate(cases, results, suites)
    assert [r["id"] for r in report.tests] == sorted(c.id for c in (*cases, STATIC))
    assert [
        (b.check, b.unit, b.file, b.symbol, b.measured, b.limit)
        for b in report.breaches
    ] == [
        ("tests.slow", "alpha", "tests/test_alpha.py", A.id, 1.2, 1),
        ("tests.slow", "beta", "tests/test_beta.py", B.id, 1.2, 1),
    ]
    assert [u["total_seconds"] for u in report.units] == [10, 5]
    assert not report.incomplete


def test_thresholds_use_unrounded_measurements_and_report_tenths() -> None:
    """Exactly one, sixty and three hundred seconds pass. Any excess fails."""
    for epsilon in (0.0, 0.001):
        report = evaluate(
            (A, C),
            (Result(A.id, "passed", call=1 + epsilon), Result(C.id, "passed")),
            (Suite("alpha", "unit", 60 + epsilon), Suite("alpha", "contract", 240)),
        )
        expected = [
            ("tests.slow", 1),
            ("tests.total-time", 300),
            ("tests.unit-time", 60),
        ]
        assert [(b.check, b.measured) for b in report.breaches] == (
            expected if epsilon else []
        )
        assert report.units[0]["total_seconds"] == 300
        assert report.units[0]["unit_seconds"] == 60


def test_a_lost_suite_has_one_aggregate_breach_with_an_outcome_for_each_id() -> None:
    """Interrupted integration leaves independent measurements intact."""
    other = replace(SHARED, id="tests/test_together.py::test_again")
    report = evaluate(
        (SHARED, A, other),
        (Result(A.id, "passed"),),
        (
            Suite("alpha", "unit", 3),
            Suite(None, "integration", 15, "missing result file"),
        ),
    )
    (breach,) = report.breaches
    assert (breach.check, breach.unit, breach.file, breach.symbol) == (
        "tests.failed",
        None,
        "",
        "integration",
    )
    assert "missing result file" in breach.text
    assert report.incomplete
    assert report.units[0]["total_seconds"] == 3
    for row in report.tests:
        if row["suite"] == "integration":
            assert row["outcome"] == "missing" and row["duration"] is None
            assert row["reason"] == breach.text


def test_a_missing_wall_clock_cannot_look_like_a_zero_duration_suite() -> None:
    """A missing suite is incomplete even if every test reported a pass."""
    report = evaluate((A,), (Result(A.id, "passed"),), ())
    (breach,) = report.breaches
    assert (breach.check, breach.unit, breach.symbol) == (
        "tests.failed",
        "alpha",
        "unit",
    )
    assert report.units[0]["total_seconds"] is None
    assert report.units[0]["unit_seconds"] is None


def test_extra_missing_duplicate_and_deselected_results_are_not_passing_evidence() -> (
    None
):
    """Reject each inconsistency once and keep the collected IDs unique."""
    rogue = "tests/test_other.py::test_missing"
    suite = (Suite("alpha", "unit", 1),)
    ok = Result(A.id, "passed")
    for cases, results, expected in (
        ((A, A), (ok,), "missing"),
        ((A,), (ok, ok), "missing"),
        ((A,), (Result(A.id, "deselected"),), "deselected"),
        ((A,), (), "missing"),
        ((A,), (ok, Result(rogue, "passed")), "passed"),
    ):
        report = evaluate(cases, results, suite)
        (breach,) = report.breaches
        assert breach.check == "tests.failed"
        assert breach.symbol == (rogue if expected == "passed" else A.id)
        assert [r["outcome"] for r in report.tests if r["id"] == A.id] == [expected]
        assert report.incomplete


def test_each_test_failure_and_each_uncollectable_file_is_reported_once() -> None:
    """Two similar test names in separate files remain two failures."""
    run = Run(
        (A, B, STATIC),
        (Result(A.id, "failed"), Result(B.id, "error"), STATIC_PASS),
        (Suite("alpha", "unit", 3), Suite("beta", "unit", 2)),
        ("tests/bad.py", "tests/bad.py", "tests/broken.py"),
    )
    report = measure(run, SOURCES, HITS)
    assert [b.file for b in report.breaches] == [
        "tests/bad.py",
        "tests/broken.py",
        "tests/test_alpha.py",
        "tests/test_beta.py",
    ]
    assert {b.check for b in report.breaches} == {"tests.failed"}
    complete = measure(replace(run, collection_errors=()), SOURCES, HITS)
    assert not complete.incomplete and complete.breaches


@pytest.mark.parametrize("outcome", ["skipped", "xfailed", "xpassed"])
def test_conditional_test_outcomes_stay_visible_for_the_release_check(
    outcome: str,
) -> None:
    """A generic report can have no breach and still lack release evidence."""
    report = evaluate(
        (A,), (Result(A.id, outcome, reason="platform"),), (Suite("alpha", "unit", 1),)
    )
    assert not report.breaches
    assert report.tests[0]["reason"] == "platform"
    assert report.tests[0]["outcome"] == outcome
    assert report.incomplete


def test_the_emergency_stop_is_cumulative_within_one_unit() -> None:
    """A 50-second unit suite leaves 550 seconds, and a sibling can finish."""
    assert remaining(50) == 550
    assert remaining(600) == remaining(601) == 0
    report = evaluate(
        (A, C, B),
        (Result(A.id, "passed"), Result(B.id, "passed")),
        (
            Suite("alpha", "unit", 50),
            Suite("alpha", "contract", 550, "timeout"),
            Suite("beta", "unit", 5),
        ),
    )
    failure, total = report.breaches
    assert (failure.check, failure.unit, failure.file, failure.symbol) == (
        "tests.failed",
        "alpha",
        "",
        "contract",
    )
    assert failure.measured == failure.limit == 600
    assert (total.check, total.measured, total.limit) == ("tests.total-time", 600, 300)
    assert report.incomplete
    assert report.units[0]["total_seconds"] == 600
    assert report.units[1]["total_seconds"] == 5
    assert {r["id"]: r["outcome"] for r in report.tests} == {
        A.id: "passed",
        B.id: "passed",
        C.id: "missing",
        STATIC.id: "passed",
    }


def test_a_unit_that_times_out_before_contracts_records_one_stop() -> None:
    """There is no second interrupted suite when contracts never started."""
    report = evaluate((A, C), (), (Suite("alpha", "unit", 600),))
    assert [(b.check, b.symbol) for b in report.breaches] == [
        ("tests.failed", "unit"),
        ("tests.total-time", ""),
        ("tests.unit-time", ""),
    ]
    assert report.units[0]["total_seconds"] == 600
    assert [r["outcome"] for r in report.tests].count("missing") == 2


def test_three_healthy_units_can_run_longer_than_the_safety_limit_together() -> None:
    """Neither another unit nor integration spends any part of a unit clock."""
    ids = ("alpha", "beta", "gamma")
    cases = tuple(Case(f"{name}.py::test_db", name, "contract") for name in ids)
    run = Run(
        (STATIC, *cases, SHARED),
        (STATIC_PASS, *(Result(c.id, "passed") for c in (*cases, SHARED))),
        (
            *(Suite(name, "contract", 240) for name in ids),
            Suite(None, "integration", 650),
        ),
    )
    sources = {**SOURCES, "src/c.py": ("gamma", 4)}
    report = measure(run, sources, {**HITS, "src/c.py": HITS["src/a.py"]})
    assert not report.breaches and not report.incomplete
    assert [unit["total_seconds"] for unit in report.units] == [240, 240, 240]


@pytest.mark.parametrize("duration", [-1.0, float("nan"), float("inf"), True])
def test_bad_clocks_cannot_produce_a_verdict(duration: float) -> None:
    """An invalid phase cannot cancel out a valid measured duration."""
    with pytest.raises(ValueError, match="finite"):
        remaining(duration)
    with pytest.raises(ValueError, match="finite"):
        evaluate(
            (A,), (Result(A.id, "passed", duration, 1.0),), (Suite("alpha", "unit", 2),)
        )


def test_a_malformed_controller_inventory_is_rejected() -> None:
    """Ambiguous attribution and unrecognized runner statuses must fail closed."""
    with pytest.raises(ValueError, match="Duplicate wall"):
        evaluate((), (), (Suite("alpha", "unit", 1),) * 2)
    with pytest.raises(ValueError, match="Invalid suite"):
        evaluate((replace(A, unit="absent"),), (), ())
    with pytest.raises(ValueError, match="Invalid static"):
        evaluate((replace(A, unit=None, suite="static"),), (), ())
    with pytest.raises(ValueError, match="Unknown test outcome"):
        evaluate((A,), (Result(A.id, "green"),), (Suite("alpha", "unit", 1),))


def test_run_records_and_report_rows_cannot_be_changed_after_reconciliation() -> None:
    """Controller inputs and report rows retain their values after cleanup."""
    report = evaluate((), (), ())
    with pytest.raises(FrozenInstanceError):
        setattr(STATIC_PASS, "outcome", "failed")
    assert isinstance(report.tests[0], MappingProxyType)
    assert isinstance(report.units[0], MappingProxyType)
