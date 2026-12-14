"""Reconcile trusted schedules and observations once, before applying legacy rules."""

from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from math import fsum, isfinite
from types import MappingProxyType

from ._coverage import Coverage as Coverage
from ._coverage import coverage_rows
from ._records import Breach
from ._rules import LIMITS

_UNIT = LIMITS["tests.unit-time"]
_TOTAL = LIMITS["tests.total-time"]
_STOP = LIMITS["tests.failed"]
_SLOW = LIMITS["tests.slow"]
STATIC_ID = "tests/test_standard.py::test_standard"
_OUTCOMES = frozenset(
    {
        "passed",
        "failed",
        "error",
        "skipped",
        "xfailed",
        "xpassed",
        "deselected",
        "missing",
    }
)
type Key = tuple[str | None, str]
type Row = Mapping[str, object]


@dataclass(frozen=True)
class Case:
    id: str
    unit: str | None
    suite: str


@dataclass(frozen=True)
class Result:
    """A runner emits one final outcome after resolving all three phases."""

    id: str
    outcome: str
    setup: float = 0.0
    call: float = 0.0
    teardown: float = 0.0
    reason: str | None = None


@dataclass(frozen=True)
class Suite:
    """One observed wall time, including time spent before an interruption."""

    unit: str | None
    suite: str
    seconds: float
    problem: str | None = None


@dataclass(frozen=True)
class Run:
    cases: tuple[Case, ...]
    results: tuple[Result, ...]
    suites: tuple[Suite, ...]
    collection_errors: tuple[str, ...] = ()


@dataclass(frozen=True)
class Measurement:
    breaches: tuple[Breach, ...]
    tests: tuple[Row, ...]
    units: tuple[Row, ...]
    incomplete: tuple[str, ...]


def _seconds(*values: float) -> float:
    if any(isinstance(v, bool) or not isfinite(v) or v < 0 for v in values):
        raise ValueError("Elapsed seconds must be finite and nonnegative.")
    return fsum(values)


def remaining(unit_seconds: float) -> float:
    """The controller shares one emergency clock across each unit's suites."""
    return max(0.0, _STOP - _seconds(unit_seconds))


def _failure(unit: str | None, file: str, symbol: str, text: str) -> Breach:
    return Breach("tests.failed", unit, file, symbol, None, None, text)


def _clock(key: Key, seconds: float, limit: int, check: str) -> Breach:
    unit, label = key
    if check == "tests.failed":
        text = f"{unit} stopped during {label}. Bring cumulative time below {limit}s."
        return Breach(check, unit, "", label, round(seconds, 1), limit, text)
    text = f"Reduce {unit} {label} time to {limit}s or less."
    return Breach(check, unit, "", "", round(seconds, 1), limit, text)


def _suite_problems(
    run: Run, owners: set[str]
) -> tuple[dict[Key, float], dict[Key, Breach]]:
    """One aggregate failure for a stopped suite, even if it lost many results."""
    expected = {(c.unit, c.suite) for c in run.cases}
    allowed: set[Key] = {(None, "integration"), (None, "static")}
    allowed.update((unit, name) for unit in owners for name in ("unit", "contract"))
    clocks: dict[Key, float] = {}
    issues: dict[Key, Breach] = {}
    for suite in run.suites:
        key = suite.unit, suite.suite
        if key in clocks:
            raise ValueError(f"Duplicate wall time for {key}")
        clocks[key] = _seconds(suite.seconds)
        if suite.problem is not None:
            place = suite.unit or "shared"
            text = f"Repeat {place} {suite.suite} after fixing the interruption ({suite.problem})."
            issues[key] = _failure(suite.unit, "", suite.suite, text)
    if unknown := (expected | clocks.keys()) - allowed:
        raise ValueError(f"Invalid suite owner or suite name: {unknown}")
    for unit in owners:
        first = clocks.get((unit, "unit"), 0.0)
        elapsed = _seconds(first, clocks.get((unit, "contract"), 0.0))
        if elapsed >= _STOP:
            name = "unit" if first >= _STOP else "contract"
            spent = first if name == "unit" else elapsed
            issues[unit, name] = _clock((unit, name), spent, _STOP, "tests.failed")
        if first >= _STOP:
            clocks.setdefault((unit, "contract"), 0.0)
    for owner, name in expected - clocks.keys() - {(None, "static")}:
        text = f"Restore missing {name} suite evidence for {owner or 'shared'}."
        issues[owner, name] = _failure(owner, "", name, text)
    return clocks, issues


def _timings(
    unit: str, clocks: Mapping[Key, float], problems: Mapping[Key, Breach]
) -> tuple[dict[str, float | None], list[Breach]]:
    first = clocks.get((unit, "unit"), 0.0)
    total = first + clocks.get((unit, "contract"), 0.0)
    issues = []
    if first > _UNIT:
        issues.append(_clock((unit, "unit"), first, _UNIT, "tests.unit-time"))
    if total > _TOTAL:
        issues.append(_clock((unit, "total"), total, _TOTAL, "tests.total-time"))
    missing = {
        name
        for name in ("unit", "contract")
        if (unit, name) in problems and (unit, name) not in clocks
    }
    return {
        "unit_seconds": None if "unit" in missing else round(first, 1),
        "total_seconds": None if missing else round(total, 1),
    }, issues


def _row(case: Case, result: Result) -> tuple[Row, list[Breach]]:
    duration = _seconds(result.setup, result.call, result.teardown)
    file = case.id.partition("::")[0]
    issues = []
    if case.suite == "unit" and duration > _SLOW:
        text = f"Reduce {case.id} to {_SLOW}s or less including setup and teardown."
        issues.append(
            Breach(
                "tests.slow", case.unit, file, case.id, round(duration, 1), _SLOW, text
            )
        )
    status = result.outcome
    if status not in _OUTCOMES:
        raise ValueError(f"Unknown test outcome for {case.id}: {status!r}")
    row = {
        "id": case.id,
        "unit": case.unit,
        "suite": case.suite,
        "duration": None if status in {"missing", "deselected"} else round(duration, 1),
        "outcome": status,
        "reason": result.reason,
    }
    return MappingProxyType(row), issues


def _reconcile(
    case: Case, results: list[Result], occurrences: int, problem: Breach | None
) -> tuple[Row, list[Breach]]:
    if occurrences == 0:
        result = Result(case.id, "missing", reason="Reserve the trusted static test")
    elif len(results) > 1 or occurrences > 1:
        result = Result(case.id, "missing", reason="Duplicate collection or result")
    elif not results:
        reason = problem.text if problem else "No result recorded"
        result = Result(case.id, "missing", reason=reason)
    else:
        result = results[0]
    row, issues = _row(case, result)
    if (
        result.outcome == "missing"
        and problem
        and len(results) <= 1
        and occurrences == 1
    ):
        return row, issues
    if result.outcome == "passed":
        return row, issues
    if case.suite != "static" and result.outcome in {"skipped", "xfailed", "xpassed"}:
        return row, issues
    file = case.id.partition("::")[0]
    detail = result.reason or result.outcome
    text = f"Fix {case.id} ({detail}) and run it exactly once."
    issues.append(_failure(case.unit, file, case.id, text))
    return row, issues


def _tests(run: Run, problems: Mapping[Key, Breach]) -> tuple[list[Row], list[Breach]]:
    schedule = {case.id: case for case in run.cases}
    counts = Counter(case.id for case in run.cases)
    outcomes: dict[str, list[Result]] = defaultdict(list)
    for result in run.results:
        outcomes[result.id].append(result)
    rows = []
    issues = []
    if STATIC_ID not in schedule:
        schedule[STATIC_ID] = Case(STATIC_ID, None, "static")
    for name in sorted(schedule):
        case = schedule[name]
        if (case.suite == "static") != (name == STATIC_ID):
            raise ValueError(f"Invalid static test assignment for {name}")
        key = case.unit, case.suite
        problem = problems.get(key)
        if case.suite == "contract" and problem is None:
            stopped = problems.get((case.unit, "unit"))
            if stopped and stopped.limit == _STOP:
                problem = stopped
        row, faults = _reconcile(case, outcomes[name], counts[name], problem)
        rows.append(row)
        issues.extend(faults)
    for name in outcomes.keys() - schedule.keys():
        text = f"Remove the unscheduled result or collect {name} before execution."
        issues.append(_failure(None, name.partition("::")[0], name, text))
    for file in set(run.collection_errors):
        msg = (
            f"Repair collection of {file}."
            if file
            else "Restore complete pytest results and coverage."
        )
        issues.append(_failure(None, file, "", msg))
    return rows, issues


def _order(b: Breach) -> tuple[str, str, str, str, str]:
    return b.check, b.unit or "", b.file, b.symbol, b.text


def measure(
    run: Run,
    sources: Mapping[str, tuple[str, int]],
    coverage: Mapping[str, Coverage],
    changed: Mapping[str, frozenset[int]] | None = None,
) -> Measurement:
    """Reconcile a complete run against project-relative files and collected IDs."""
    files: dict[str, list[str]] = defaultdict(list)
    for path, (unit, _) in sources.items():
        files[unit].append(path)
    clocks, problems = _suite_problems(run, set(files))
    tests, issues = _tests(run, problems)
    issues.extend(problems.values())
    for path in coverage.keys() - sources.keys():
        issues.append(_failure(None, path, "", f"Map {path} to an owned source file."))
    units = []
    for unit, paths in sorted(files.items()):
        times, budgets = _timings(unit, clocks, problems)
        values, floors = coverage_rows(unit, paths, coverage, changed)
        issues.extend(budgets)
        issues.extend(floors)
        lines = sum(sources[p][1] for p in paths)
        units.append(
            MappingProxyType({"id": unit, "source_lines": lines, **times, **values})
        )
    breaches = tuple(sorted(issues, key=_order))
    return Measurement(
        breaches, tuple(tests), tuple(units), _incomplete(tests, breaches)
    )


def _incomplete(tests: list[Row], breaches: tuple[Breach, ...]) -> tuple[str, ...]:
    """Distinguish a known failing test from gaps in the evidence."""
    completed = {row["id"] for row in tests if row["outcome"] in {"failed", "error"}}
    incomplete = [
        b.text
        for b in breaches
        if b.check == "tests.failed" and b.symbol not in completed
    ]
    incomplete.extend(
        f"{row['id']} was {row['outcome']}"
        for row in tests
        if row["outcome"] in {"skipped", "xfailed", "xpassed"}
    )
    return tuple(incomplete)
