"""Verify isolated mutation evidence on a two-site example."""

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from mcp_dispatch.standard import (
    _controller,
    _measurement,
    _mutation,
    _pytest,
    _stage,
    _static,
    _watch,
)
from mcp_dispatch.standard._analysis import Analysis
from mcp_dispatch.standard._diff import Delta
from mcp_dispatch.standard._measurement import STATIC_ID, Case, Result, Run
from tests.test_standard_static import INTRO, PATH, make, snapshot

CODE = INTRO + b"\ndef less(a, b):\n    return a < b\n"
TEST = "tests/test_demo.py"
SUITE = b'''import pytest
from pathlib import Path
import demo

def test_unit():
    """Exercise the changed line."""
    demo.less(1, 2)

def test_other():
    """Detect accidental execution of unrelated tests in a mutant."""
    assert "return a < b" in Path(demo.__file__).read_text()

@pytest.mark.contract
def test_contract():
    """An assertion outside the unit suite must not kill either mutant."""
    assert demo.less(1, 2)
'''


@pytest.mark.contract
@pytest.mark.parametrize("strong", [False, True])
def test_comparison_and_return_survive_only_weak_tests(tmp_path, monkeypatch, strong):
    """Measure once and observe two isolated reruns of the covering unit test."""
    tests = SUITE
    if strong:
        tests = tests.replace(
            b"    demo.less(1, 2)",
            b"    assert demo.less(1, 2)\n    assert not demo.less(2, 2)",
        )
    data = make(snapshot(**{PATH: CODE, TEST: tests}), snapshot())
    monkeypatch.setattr(_stage, "reserved", lambda *_: Result(STATIC_ID, "passed"))
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.setattr(_stage, "_tools", lambda *_: (Path(sys.executable), site))
    monkeypatch.setattr(_static, "ruff_sizes", lambda *_: [])
    observed = _controller.collect(data, tmp_path, None)
    report = _static.report(data, "dev", observed)
    assert not report.breaches
    assert len(report.tests) == 4
    assert not report.evidence["incomplete"]
    assert report.evidence["mutation_sites"] == 2
    elapsed = report.evidence["mutation_seconds"]
    assert isinstance(elapsed, float) and elapsed > 0
    assert (tmp_path / "project" / PATH).read_bytes() == CODE
    assert len(report.findings) == (0 if strong else 2)
    if not strong:
        first, second = observed.findings
        assert set(report.findings) == {first, second}
        assert first.symbol == second.symbol == "less"
        assert first.measured == second.measured == 5
        assert "'return a < b' and 'return None'" in first.text
        assert "'a < b' and 'a >= b'" in second.text


ID = TEST + "::test_unit"
RUN = Run((Case(ID, "demo", "unit"),), (Result(ID, "passed"),), ())
COVERAGE = Analysis({}, {PATH: {5: (ID,)}}, ())


def selection():
    head = make(snapshot(**{PATH: CODE, TEST: SUITE}))
    return replace(head, delta=Delta({}, {PATH: frozenset({5})}))


def test_absent_base_and_missing_evidence_are_distinct_from_zero_sites(tmp_path):
    """Report unknown evidence with its reason and zero only for an observed empty set."""
    data = selection()
    absent = replace(data, delta=None)
    empty = _mutation.measure(absent, COVERAGE, RUN, tmp_path, tmp_path)
    assert empty == _mutation.Evidence()
    for contexts in ({}, {PATH: {5: ("unrecognized",)}}):
        broken = replace(COVERAGE, contexts=contexts)
        missing = _mutation.measure(data, broken, RUN, tmp_path, tmp_path)
        assert missing.sites is missing.seconds is None
        assert "selection unavailable" in missing.incomplete[0]
    contract = replace(RUN, cases=(Case(ID, "demo", "contract"),))
    measured = _mutation.measure(data, COVERAGE, contract, tmp_path, tmp_path)
    assert measured == _mutation.Evidence(0, 0.0)


def test_failed_baseline_cannot_hide_a_survivor(tmp_path):
    """An existing failure proves nothing about whether a change was noticed."""
    failed = replace(RUN, results=(Result(ID, "failed"),))
    with patch.object(_mutation, "_launch") as launch:
        measured = _mutation.measure(selection(), COVERAGE, failed, tmp_path, tmp_path)
    launch.assert_not_called()
    assert measured.sites == 2 and not measured.findings
    assert len(measured.incomplete) == 2
    assert all("passing baseline" in message for message in measured.incomplete)


@pytest.mark.parametrize(
    "record",
    [
        {"exit": 1},
        {"origin": "original"},
        {"error": True},
        {"collected": []},
        {"collected": [ID, ID]},
        {"outcomes": []},
        {"outcomes": {"unselected": "passed"}},
        {"outcomes": {}},
        {"outcomes": {ID: "skipped"}},
        {"outcomes": {ID: "missing"}},
    ],
)
def test_a_successful_exit_alone_cannot_report_a_survivor(record):
    """The module origin, selected IDs, exit and outcomes must agree."""
    row = dict(
        exit=0, origin="mutant", error=False, collected=[ID], outcomes={ID: "passed"}
    )
    with pytest.raises(ValueError):
        _mutation._result({**row, **record}, 0, "mutant", (ID,))


def test_collection_and_fixture_errors_after_loading_count_as_detected():
    """The first actual error may precede the rest of the selected cases."""
    row: dict[str, object] = dict(exit=2, origin=None, error=True)
    assert not _mutation._result(row, 2, "mutant", (ID,))
    row = dict(
        exit=1,
        origin="mutant",
        error=False,
        collected=[ID, "x"],
        outcomes={ID: "error"},
    )
    assert not _mutation._result(row, 1, "mutant", (ID, "x"))


def test_a_timeout_counts_only_when_the_selected_mutant_loaded(tmp_path, monkeypatch):
    """Start from the same immutable bytes every time and discard each copy."""
    folders = []

    def launch(python, folder, job):
        folders.append(folder)
        assert not any(previous.exists() for previous in folders[:-1])
        assert job["selected"] == (ID,)
        target = Path(job["target"])
        assert target.read_bytes() != CODE
        if len(folders) == 1:
            Path(job["loaded"]).write_text(str(target), encoding="utf-8")
        return None

    monkeypatch.setattr(_mutation, "_launch", launch)
    result = _mutation.measure(selection(), COVERAGE, RUN, tmp_path, tmp_path)
    assert len(set(folders)) == result.sites == 2
    assert not result.findings and len(result.incomplete) == 1
    assert "Confirm execution" in result.incomplete[0]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("event", [None, "malformed", "{}", "[]"])
def test_a_missing_or_malformed_result_leaves_evidence_incomplete(
    tmp_path, monkeypatch, event
):
    """Every selected site must retain its own reason when reporting fails."""

    def launch(python, folder, job):
        Path(job["loaded"]).write_text(job["target"], encoding="utf-8")
        if event is not None:
            Path(job["events"]).write_text(event, encoding="utf-8")
        return 0

    monkeypatch.setattr(_mutation, "_launch", launch)
    result = _mutation.measure(selection(), COVERAGE, RUN, tmp_path, tmp_path)
    assert result.sites == len(set(result.incomplete)) == 2
    assert not result.findings


def test_deadline_reuses_the_unit_budget_and_stops_the_process_group(tmp_path):
    """A timed out suite may leave descendants which the controller must stop."""
    process = Mock(returncode=None)
    process.wait.side_effect = subprocess.TimeoutExpired("pytest", _measurement._UNIT)
    with (
        patch.object(subprocess, "Popen") as start,
        patch.object(_watch, "_stop") as stop,
    ):
        start.return_value.__enter__.return_value = process
        assert _mutation._launch(tmp_path / "python", tmp_path, {}) is None
    process.wait.assert_called_once_with(timeout=_measurement._UNIT)
    assert start.call_args.kwargs["start_new_session"]
    stop.assert_called_once_with(process)


def test_incomplete_pytest_phases_are_not_a_detected_mutant():
    """A missing call result differs from a genuine setup or teardown failure."""
    selected = _pytest._Selected([ID])
    with pytest.raises(ValueError, match="Unexpected mutation"):
        selected.pytest_runtest_logreport(Mock(nodeid="other"))
    selected.pytest_runtest_logreport(Mock(nodeid=ID, when="setup", failed=False))
    assert selected.outcomes() == {ID: "missing"}


def test_selected_runner_confirms_actual_execution_and_excludes_contracts(
    tmp_path, monkeypatch
):
    """The expected module and executed path must both refer to the mutation."""
    project = tmp_path / "source"
    project.mkdir()
    target = str(project / "demo/__init__.py")
    events = tmp_path / "events.json"
    loaded = tmp_path / "loaded"
    job = {
        "module": "demo",
        "target": target,
        "events": str(events),
        "loaded": str(loaded),
        "sources": [str(project / "demo")],
        "paths": [str(project)],
        "selected": [ID, "marked"],
    }
    hooks: list[Callable[[str, tuple[object, ...]], None]] = []
    monkeypatch.chdir(project)
    monkeypatch.setattr(sys, "addaudithook", hooks.append)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(sys, "pycache_prefix", None)
    monkeypatch.setattr(os, "environ", dict(os.environ))

    def fake_pytest(args, plugins):
        assert "-x" in args and TEST in args and "tests/test_standard.py" not in args
        (observe,) = hooks
        code = (SimpleNamespace(co_filename=target),)
        observe("exec", code)
        monkeypatch.setitem(sys.modules, "demo", SimpleNamespace(__file__=target))
        observe("exec", (SimpleNamespace(co_filename="elsewhere"),))
        assert not loaded.exists()
        observe("exec", code)
        (selected,) = plugins
        item = Mock(nodeid=ID)
        item.get_closest_marker.return_value = None
        session = SimpleNamespace(
            items=[item, Mock(nodeid="other"), Mock(nodeid="marked")]
        )
        selected.pytest_collection_finish(session)
        assert session.items == [item]
        selected.pytest_collectreport(Mock(failed=True))
        selected.pytest_runtest_logreport(Mock(nodeid=ID, when="setup", failed=True))
        return 1

    monkeypatch.setattr(pytest, "main", fake_pytest)
    assert _pytest.main(job) == 1
    assert loaded.read_text(encoding="utf-8") == target
    assert json.loads(events.read_text(encoding="utf-8")) == {
        "collected": [ID],
        "error": True,
        "exit": 1,
        "origin": target,
        "outcomes": {ID: "error"},
    }


def test_source_copy_keeps_its_bom_and_unselected_files(tmp_path, monkeypatch):
    """Mutate only the selected source and preserve its original encoding."""
    head = make(snapshot(**{PATH: b"\xef\xbb\xbf" + CODE, TEST: SUITE}))
    data = replace(head, delta=Delta({}, {PATH: frozenset({5})}))

    def launch(python, folder, job):
        target = Path(job["target"])
        assert target.read_bytes().startswith(b"\xef\xbb\xbf" + INTRO)
        assert (folder / "project" / TEST).read_bytes() == SUITE
        Path(job["loaded"]).write_text(str(target), encoding="utf-8")
        return None

    monkeypatch.setattr(_mutation, "_launch", launch)
    result = _mutation.measure(data, COVERAGE, RUN, tmp_path, tmp_path)
    assert result.sites == 2 and not result.incomplete
    unchanged = replace(data, delta=Delta({}, {}))
    no_sites = _mutation.measure(unchanged, COVERAGE, RUN, tmp_path, tmp_path)
    assert no_sites.sites == 0 and not no_sites.incomplete
