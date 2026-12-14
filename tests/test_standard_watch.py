"""Small subprocesses exercise the controller independently of the pytest plugin."""

import json
import sys
from dataclasses import asdict, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any
from unittest.mock import Mock, patch

import pytest

from mcp_dispatch.standard import _measurement, _watch
from mcp_dispatch.standard._measurement import (
    STATIC_ID,
    Case,
    Coverage,
    Measurement,
    Result,
    Run,
    Suite,
    measure,
)

A = Case("tests/test_a.py::test_a", "alpha", "unit")
B = Case("tests/test_b.py::test_b", "beta", "unit")
C = Case("tests/test_b.py::test_service", "beta", "contract")
D = Case("tests/test_d.py::test_d", "delta", "unit")
I = Case("tests/test_all.py::test_joint", None, "integration")
OWNERS = {case.id.partition("::")[0]: case.unit for case in (A, B, C, D, I)}
type Event = dict[str, Any]


def inventory(*cases: Case) -> Event:
    return {"event": "inventory", "cases": [asdict(c) for c in cases]}


def start(case: Case) -> Event:
    return dict(event="start", unit=case.unit, suite=case.suite)


def result(case: Case, outcome: str = "passed") -> Event:
    return dict(event="result", **asdict(Result(case.id, outcome, 0.1, 0.2, 0.3)))


def suite(case: Case, seconds: float = 1, outcome: str = "passed") -> list[Event]:
    group = start(case)
    return [group, result(case, outcome), dict(group, event="end", seconds=seconds)]


def finish(code: int = 0) -> Event:
    return {"event": "finish", "exit": code, "origins": {"example": "/example.py"}}


def measured(run: Run) -> Measurement:
    run = replace(
        run,
        cases=(*run.cases, Case(STATIC_ID, None, "static")),
        results=(*run.results, Result(STATIC_ID, "passed")),
    )
    sources = {f"{unit}.py": (unit, 1) for unit in OWNERS.values() if unit}
    hits = {path: Coverage(frozenset(), frozenset()) for path in sources}
    return measure(run, sources, hits)


# Commands in this fixture are listed in the job under the expected exclusions.
# A repeated owner or an unexpected retry therefore can't accidentally pass.
_PROCESS = r"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

config = Path(sys.argv[1])
job = json.loads(config.read_text(encoding="utf-8"))
folder = config.parent
assert sys.flags.isolated and Path(__file__).is_absolute() and config.is_absolute()
assert Path.cwd() == Path(job["project"])
assert os.getcwd() not in sys.path
assert not {"SENTINEL", "PYTHONPATH", "PYTEST_ADDOPTS", "COVERAGE_FILE"} & os.environ.keys()
assert os.environ["UV_OFFLINE"] == os.environ["HF_HUB_OFFLINE"] == "1"
assert os.environ["FASTEMBED_CACHE_PATH"] == os.environ["UV_CACHE_DIR"] == "/explicit"
assert os.environ["HOME"] == os.environ["TMPDIR"] == str(folder)
assert os.getpid() == os.getpgrp()
assert os.environ["PATH"].split(os.pathsep) == [str(Path(sys.executable).parent), "/usr/bin"]
events, data = Path(job["events"]), Path(job["coverage"])
assert events.parent == data.parent == folder and not events.exists() and not data.exists()
exclude = ",".join(job["exclude"])
rows = job["streams"][exclude]
if not rows:
    sys.exit(0)
data.write_bytes(b"coverage:" + exclude.encode())
code = 0
with events.open("x", encoding="utf-8") as stream:
    for row in rows:
        if row == "sleep":
            time.sleep(2)
        elif row == "child":
            process = subprocess.Popen(
                [sys.executable, "-c",
                "import time; time.sleep(0.6); open('leaked', 'w').close()"]
            )
        elif row == "wait":
            time.sleep(0.7)
        elif row == "missing":
            data.unlink()
        elif row == "truncate":
            time.sleep(0.1)
            stream.seek(0)
            stream.truncate()
        elif row == "partial":
            stream.write('{"event":')
            stream.flush()
            time.sleep(0.08)
            print('"inventory", "cases": []}', file=stream, flush=True)
        elif row == "broken":
            print("invalid json", file=stream, flush=True)
        elif row == "exit":
            sys.exit(77)
        else:
            print(json.dumps(row), file=stream, flush=True)
            if isinstance(row, dict):
                code = row.get("exit", code)
sys.exit(code)
"""


@pytest.fixture
def runner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    script = tmp_path / "observer.py"
    script.write_text(_PROCESS, encoding="utf-8")
    project = tmp_path / "candidate"
    project.mkdir()
    monkeypatch.setattr(_watch, "_SCRIPT", script)
    for name in ("SENTINEL", "PYTHONPATH", "COVERAGE_FILE", "PYTEST_ADDOPTS"):
        monkeypatch.setenv(name, "secret")
    for name in ("UV_CACHE_DIR", "FASTEMBED_CACHE_PATH"):
        monkeypatch.setenv(name, "/explicit")
    monkeypatch.setenv("PATH", ":.:/usr/bin:relative")

    def launch(first: list[Any], **rest: list[Any]) -> _watch.Observed:
        job = {
            "owners": MappingProxyType(OWNERS),
            "project": str(project),
            "streams": {"": first, **rest},
        }
        return _watch.watch(Path(sys.executable), project, job, tmp_path)

    return launch


@pytest.mark.contract
def test_a_failure_never_stops_the_remaining_owners_or_integration(runner: Any) -> None:
    """The emergency clock belongs to each unit, and integration has its own time."""
    contracts = [replace(c, suite="contract") for c in (A, B, D)]
    rows = [inventory(*contracts, I)]
    for case in contracts:
        rows.extend(suite(case, 240, "failed" if case == contracts[0] else "passed"))
    observed = runner([*rows, *suite(I, 620), finish(1)])
    assert not observed.incomplete
    assert observed.seconds > 0
    assert observed.run.suites[-1] == Suite(None, "integration", 620)
    assert [r.outcome for r in observed.run.results] == [
        "failed",
        "passed",
        "passed",
        "passed",
    ]
    assert observed.origins == {"example": "/example.py"}
    assert observed.data[0].read_bytes() == b"coverage:"
    (failure,) = measured(observed.run).breaches
    assert (failure.check, failure.symbol) == ("tests.failed", A.id)


@pytest.mark.contract
def test_the_contract_clock_keeps_unit_time_and_siblings_resume_once(
    runner: Any, tmp_path: Path
) -> None:
    """Spend 599.85 seconds on the first suite, then hang with a subprocess."""
    scheduled = inventory(A, B, C, D, I)
    first = [scheduled, *suite(A), *suite(B, 599.85), start(C), "child", "sleep"]
    resumed = [scheduled, *suite(D), *suite(I), "wait", finish()]
    observed = runner(first, **{"alpha,beta": resumed})
    assert not (tmp_path / "candidate/leaked").exists()
    assert observed.incomplete and len(observed.data) == 2
    assert observed.data[1].read_bytes() == b"coverage:alpha,beta"
    assert observed.run.cases == (A, B, C, D, I)
    assert [r.id for r in observed.run.results] == [A.id, B.id, D.id, I.id]
    stop = observed.run.suites[2]
    assert stop.problem and 0.15 <= stop.seconds < 2
    report = measured(observed.run)
    (failure,) = [b for b in report.breaches if b.check == "tests.failed"]
    assert (failure.unit, failure.symbol, failure.limit) == ("beta", "contract", 600)
    assert [r["id"] for r in report.tests if r["outcome"] == "missing"] == [C.id]


@pytest.mark.contract
def test_two_stops_still_preserve_results_and_advance_to_integration(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every retry excludes finished and stopped owners and checks the inventory."""
    monkeypatch.setattr(_measurement, "_STOP", 0.08)
    scheduled = inventory(A, B, C, I)
    observed = runner(
        [scheduled, start(A), result(A), "sleep"],
        **{
            "alpha": [scheduled, start(B), "sleep"],
            "alpha,beta": [scheduled, *suite(I), finish()],
        },
    )
    assert len(observed.data) == 3 and len(observed.incomplete) == 2
    assert [r.id for r in observed.run.results] == [A.id, I.id]
    report = measured(observed.run)
    assert [(b.unit, b.symbol) for b in report.breaches] == [
        ("alpha", "unit"),
        ("beta", "unit"),
    ]
    assert {r["id"] for r in report.tests if r["outcome"] == "missing"} == {B.id, C.id}


@pytest.mark.contract
def test_a_stopped_owner_does_not_restart_for_its_own_contract(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A unit stop leaves contract IDs unrun and triggers one aggregate breach."""
    monkeypatch.setattr(_measurement, "_STOP", 0.08)
    observed = runner([inventory(B, C), start(B), "sleep"])
    assert len(observed.data) == 1 and len(observed.incomplete) == 1
    (failure,) = measured(observed.run).breaches
    assert failure.unit == "beta" and failure.symbol == "unit"


@pytest.mark.contract
def test_recovery_rejects_inventory_drift_and_keeps_the_initial_ids(
    runner: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing the collected IDs cannot erase an unrun test during recovery."""
    monkeypatch.setattr(_measurement, "_STOP", 0.08)
    observed = runner(
        [inventory(A, D), start(A), "sleep"], alpha=[inventory(A), finish()]
    )
    assert observed.run.cases == (A, D) and not observed.run.results
    assert observed.run.collection_errors == ("",)
    assert measured(observed.run).incomplete


@pytest.mark.contract
def test_an_interrupted_shared_suite_is_one_failure_with_all_its_missing_ids(
    runner: Any,
) -> None:
    """The process exits with no closing wall time or final observation."""
    second = replace(I, id=I.id + "_2")
    observed = runner([inventory(A, I, second), *suite(A), start(I), "exit"])
    assert observed.incomplete and len(observed.data) == 1
    report = measured(observed.run)
    (failure,) = report.breaches
    assert (failure.check, failure.unit, failure.file, failure.symbol) == (
        "tests.failed",
        None,
        "",
        "integration",
    )
    assert [r["id"] for r in report.tests if r["outcome"] == "missing"] == [
        I.id,
        second.id,
    ]


@pytest.mark.contract
def test_collection_and_deselection_are_reconciled_even_on_an_empty_suite(
    runner: Any,
) -> None:
    """One collection issue per file and one visible case for a removed test."""
    issue = dict(event="collection_error", file="tests/test_bad.py", reason="failed")
    observed = runner([issue, issue, inventory(A), result(A, "deselected"), finish(1)])
    assert observed.run.collection_errors == ("tests/test_bad.py",)
    assert observed.run.results[0].outcome == "deselected"
    assert measured(observed.run).incomplete


@pytest.mark.contract
def test_a_partial_line_is_not_parsed_until_complete(runner: Any) -> None:
    """A package without behavioral cases still has a valid empty inventory."""
    observed = runner(["partial", finish(5)])
    assert not observed.incomplete and not measured(observed.run).breaches


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([start(A)], "Missing inventory"),
        ([inventory(), inventory()], "Expected one inventory"),
        ([inventory(A, A)], "Duplicate pytest ID"),
        ([inventory(replace(A, unit="beta"))], "Unexpected pytest owner"),
        ([inventory(Case(STATIC_ID, None, "static"))], "Invalid pytest ID"),
        ([inventory(), finish(), finish()], "Unexpected pytest event"),
        ([inventory(), finish(1)], "Unexplained pytest failure"),
        ([inventory(), finish(3)], "Abnormal pytest exit"),
        (
            [inventory(), dict(finish(), origins={"example": "relative"})],
            "Invalid import origins",
        ),
        ([inventory(A), *suite(A), finish(5)], "Unexpected empty suite"),
        ([inventory(A), result(A)], "Test reported outside"),
        ([inventory(A), start(A), start(A)], "Unexpected suite"),
        ([inventory(A), *suite(A), start(A)], "Suite repeated"),
        ([inventory(A), *suite(A), result(A, "deselected")], "Repeated result"),
        ([inventory(A), start(A), dict(result(A), call=True)], "Elapsed seconds"),
        (
            [inventory(A), start(A), dict(result(A), call=float("nan"))],
            "Elapsed seconds",
        ),
        ([inventory(A), start(A), dict(result(A), reason=[])], "Invalid reason"),
        ([inventory(A), start(A), result(A, "invented")], "Invalid outcome"),
        (
            [inventory(A), start(A), dict(start(B), event="end", seconds=1)],
            "Unexpected pytest event",
        ),
        ([inventory(A), *suite(A, -1), finish()], "Elapsed seconds"),
    ],
)
def test_malformed_events_are_rejected_at_the_offending_row(
    tmp_path: Path, rows: list[Event], reason: str
) -> None:
    """Check the protocol violation itself before any process exit can mask it."""
    events = tmp_path / "events.jsonl"
    events.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    attempt = _watch._Attempt(_watch._Ledger(OWNERS))
    with pytest.raises(ValueError, match=reason):
        attempt.read(events, done=True)


@pytest.mark.contract
@pytest.mark.parametrize(
    "rows",
    [
        [],
        ["broken"],
        [None],
        [inventory(), "truncate", "exit"],
        [inventory(), finish(), "exit"],
        [inventory(), finish(), "missing"],
        [inventory(A), start(A), result(A), result(A)],
        [inventory(A), start(A), dict(result(A), call=1e308, teardown=1e308)],
    ],
)
def test_incomplete_or_inconsistent_process_evidence_cannot_pass(
    runner: Any, rows: list[Any]
) -> None:
    """A malformed protocol is an observed failure even when the process exits zero."""
    observed = runner(rows)
    assert observed.incomplete
    assert any(b.check == "tests.failed" for b in measured(observed.run).breaches)


def test_stopping_an_exiting_process_group_is_harmless() -> None:
    """Only an ambiguous permission error requires confirming the worker exited."""
    worker = Mock(pid=42)
    with patch("os.killpg", side_effect=[ProcessLookupError, PermissionError]):
        _watch._stop(worker)
        worker.wait.assert_not_called()
        _watch._stop(worker)
        worker.wait.assert_called_once()
    worker.kill.assert_not_called()


@pytest.mark.contract
def test_a_missing_interpreter_is_a_host_failure(tmp_path: Path) -> None:
    """A process which cannot start never supplies a candidate verdict."""
    with pytest.raises(FileNotFoundError):
        _watch.watch(tmp_path / "missing", tmp_path, {"owners": {}}, tmp_path)


@pytest.mark.contract
def test_an_exhausted_clock_cannot_start_a_contract_suite(runner: Any) -> None:
    """A complete unit wall clock at the cutoff leaves no contract budget."""
    observed = runner([inventory(B, C), *suite(B, 600), *suite(C), finish()])
    assert [r.id for r in observed.run.results] == [B.id]
    failures = [b for b in measured(observed.run).breaches if b.check == "tests.failed"]
    assert len(failures) == 1 and failures[0].symbol == "unit"


@pytest.mark.contract
@pytest.mark.parametrize("changed", [False, True])
def test_previously_removed_tests_stay_in_the_inventory_only_once(
    runner: Any, monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    """The same deselection is harmless on recovery. A changed selection is rejected."""
    monkeypatch.setattr(_measurement, "_STOP", 0.08)
    scheduled = inventory(A, B, D)
    deselect = result(D, "deselected")
    retried = (
        [start(D), result(D)] if changed else [deselect, *suite(B, 0.01), finish()]
    )
    observed = runner(
        [scheduled, deselect, start(A), "sleep"], alpha=[scheduled, *retried]
    )
    assert [r for r in observed.run.results if r.id == D.id] == [
        Result(D.id, "deselected", 0.1, 0.2, 0.3)
    ]
    assert ("Selection changed after a stop" in observed.incomplete) == changed
