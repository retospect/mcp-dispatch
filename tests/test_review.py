"""One measured suite supplies the package and release result."""

import argparse
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from mcp_dispatch import _baseline, _review, _workflows, cli, standard, tooling
from tests import test_scenarios as fixture


def measurement():
    return standard.Report(
        "mcp-dispatch==1.0.0",
        "development",
        (),
        (),
        (),
        None,
        (),
        None,
        "minor",
        ({"id": "demo"},),
        ({"id": "tests/test_data.py::test_ok", "outcome": "passed"},),
        {
            "collected": ("tests/test_data.py::test_ok",),
            "inventory_digest": "a" * 64,
            "lock_digest": hashlib.sha256(b"version = 1").hexdigest(),
            "incomplete": (),
            "release": {
                "name": "demo",
                "version": "1.0.0",
                "revision": "123",
                "tag": "v0.9.0",
            },
        },
    )


@pytest.fixture
def package(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="demo"\n', encoding="utf-8"
    )
    (tmp_path / "uv.lock").write_text("version = 1", encoding="utf-8")
    run = Mock(return_value=measurement())
    monkeypatch.setattr(standard, "run", run)
    monkeypatch.setattr(_review, "_catalogue_digest", lambda: "b" * 64)
    return run


def test_plain_package_is_measured_once_without_loading_a_host(
    package, tmp_path, capsys
):
    """The selected root controls configuration and a plain library needs no host."""
    status = cli.main(["check", "package", "--root", str(tmp_path), "--base", "abc"])
    assert status == 0
    data = json.loads(capsys.readouterr().out)
    assert (
        data["verdict"] == "pass" and data["schema"] == 1 and data["mode"] == "package"
    )
    assert data["scenarios"] == [] and data["inputs"]["host"] is None
    assert data["standard"]["base"] == "development"
    assert data["inputs"]["lock"] == hashlib.sha256(b"version = 1").hexdigest()
    package.assert_called_once_with(
        tmp_path.resolve(), base="abc", measured=True, wheel=None
    )


def test_failed_checks_and_unknown_results_cannot_pass(package, tmp_path, capsys):
    """An incomplete run is distinct from a measured failure."""
    report = measurement()
    for result, verdict in [
        (
            replace(
                report,
                breaches=(
                    standard.Breach(
                        "tests.failed", None, "", "", None, None, "Repair test"
                    ),
                ),
            ),
            "fail",
        ),
        (replace(report, evidence={"incomplete": ("no coverage",)}), "incomplete"),
        (replace(report, tests=()), "incomplete"),
    ]:
        package.return_value = result
        assert cli.main(["check", "package", "--root", str(tmp_path)]) == 1
        data = json.loads(capsys.readouterr().out)
        assert data["verdict"] == verdict and data["problems"]


def test_bad_options_and_missing_tools_do_not_emit_success(package, tmp_path, capsys):
    """Setup failures return exit two before a machine verdict can be produced."""
    for words in (
        ["release"],
        ["release", "--wheel", "a.whl"],
        ["package", "--initial-release"],
    ):
        assert cli.main(["check", *words]) == 2
    with pytest.raises(SystemExit):
        cli.main(["check", "--base", "HEAD"])
    for error in [ImportError(), RuntimeError("private")]:
        package.side_effect = error
        assert cli.main(["check", "package", "--root", str(tmp_path)]) == 2
    result = capsys.readouterr()
    assert (
        not result.out
        and "mcp-dispatch[dev]" in result.err
        and "RuntimeError: private" in result.err
    )


@pytest.mark.parametrize(
    "spec",
    [
        'host = "demo:dispatch"',
        'scenarios = "tests.cases:run"',
        'group = "demo.group"\n[project.entry-points."demo.group"]\ndemo="d:P"',
    ],
)
def test_a_declared_host_needs_installed_case_evidence(package, tmp_path, capsys, spec):
    """A missing provider, unobserved host or absent trace holds the check."""
    (tmp_path / "pyproject.toml").write_text(
        "[tool.mcp-dispatch]\n" + spec, encoding="utf-8"
    )
    assert cli.main(["check", "package", "--root", str(tmp_path)]) == 1
    assert json.loads(capsys.readouterr().out)["verdict"] == "incomplete"


@pytest.fixture
def probe(monkeypatch, tmp_path):
    def read(send, state):
        (row,) = send("get", {"path": "memory/read", "target": "A"})
        assert row.status == "read" and "A" in state.notes

    # This unit test has its own ID. Only the installed test runs the actual cases.
    monkeypatch.setattr(
        fixture, "scenarios", ({("probe", "read"): read}, fixture.scenarios[1])
    )
    return {
        "provider": "tests.test_scenarios:scenarios",
        "group": "demo",
        "output": str(tmp_path),
    }


def test_an_observed_test_supplies_one_result_for_each_declared_pair(
    tmp_path, monkeypatch, probe
):
    """The same execution supplies ordinary assertions and the retained trace."""
    monkeypatch.setenv(_review._KEY, "original")
    with _review._observe(probe, tmp_path):
        manager = Mock()
        _workflows.pytest_configure(SimpleNamespace(pluginmanager=manager))
        plugin = manager.register.call_args.args[0]
    assert os.environ[_review._KEY] == "original"
    item = SimpleNamespace(nodeid="tests/test_scenarios.py::test_installed_scenarios")
    plugin.pytest_collection_finish(SimpleNamespace(items=[item]))
    assert plugin.problems == []
    session = plugin.pytest_runtest_protocol(item)
    next(session)
    fixture.check_scenarios(fixture.dispatch, *fixture.scenarios)
    with pytest.raises(StopIteration):
        next(session)
    plugin.pytest_sessionfinish()
    problems: list[str] = []
    rows = _review._workflows(tmp_path, {item.nodeid: "passed"}, problems)
    assert not problems
    assert len(rows) == len(fixture.scenarios[0])
    assert all(r["test"] == item.nodeid and r["trace"] for r in rows)
    assert not _review._workflows(tmp_path, {item.nodeid: "failed"}, problems)
    assert problems


def test_the_fixture_runner_can_own_cases_outside_pytest(probe):
    """When no pytest case ran a declared workflow, schedule it once with its host."""
    plugin = _workflows.Workflows(probe)
    plugin.pytest_collection_finish(SimpleNamespace(items=[]))
    plugin.pytest_sessionfinish()
    assert len(plugin.rows) == len(fixture.scenarios[0])
    assert all(r["test"] is None for r in plugin.rows)


def test_provider_paths_must_resolve_inside_the_snapshot(tmp_path, monkeypatch):
    """Reject misplaced providers, broken selection and a missing host."""
    with pytest.raises(ValueError, match="test module"):
        _workflows._provider("mcp_dispatch.check:problems")
    spec = "tests.test_scenarios:scenarios"
    with monkeypatch.context() as patch:
        patch.setattr(fixture, "scenarios", ({}, None))
        with pytest.raises(ValueError, match="fixture factory"):
            _workflows._provider(spec)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match="test snapshot"):
        _workflows._provider(spec)
    plugin = _workflows.Workflows({"provider": "missing", "output": str(tmp_path)})
    plugin.pytest_collection_finish(SimpleNamespace(items=[]))
    plugin.pytest_sessionfinish()
    assert plugin.problems and not plugin.rows
    problems: list[str] = []
    assert not _review._workflows(tmp_path, {}, problems)
    assert problems


def scenario_row(case, tool, status):
    row = {
        "capability": "demo",
        "case": case,
        "selected": True,
        "duration": 0.1,
        "outcome": "passed",
        "test": None,
        "trace": [{"tool": tool, "outcomes": [{"status": status}]}],
    }
    return {**row, "evidence": _review._trace(row)}


def test_only_verified_unique_and_complete_traces_can_succeed():
    """Reject a substituted digest, empty trace or duplicate result and retain unrun cases."""
    row = scenario_row("add", "create", "committed")
    record = {"expected": [["demo", "add"]], "assigned": None, "rows": [row]}
    assert _review._match(record, {}) == [row]
    assert _review._match(dict(record, rows=[]), {})[0]["outcome"] == "incomplete"
    empty = dict(row, trace=[])
    empty["evidence"] = _review._trace(empty)
    change: dict[str, Any]
    for change in (
        {"rows": [row, row]},
        {"expected": []},
        {"rows": [empty]},
        {"rows": [dict(row, outcome="invalid")]},
        {"rows": [dict(row, evidence="replaced")]},
    ):
        with pytest.raises(ValueError):
            _review._match({**record, **change}, {})


def test_wheel_and_test_identity_are_required_for_release(tmp_path):
    """Missing results and a wheel switched after measurement independently hold release."""
    wheel = tmp_path / "test.whl"
    wheel.write_bytes(b"wheel")
    args = argparse.Namespace(mode="release", wheel=wheel, initial_release=True)
    report = measurement()
    evidence = {**report.evidence, "wheel_digest": hashlib.sha256(b"wheel").hexdigest()}
    report = replace(
        report,
        evidence=evidence,
        skipped=({"reason": "no release tag", "check": "form.bump"},),
    )
    problems: list[str] = []
    _review._validate(report, args, problems)
    assert len(problems) == 1 and "reserved" in problems[0]
    problems.clear()
    wheel.write_bytes(b"other")
    args.initial_release = False
    _review._validate(replace(report, tests=()), args, problems)
    assert len(problems) == 5


def test_the_archived_tag_and_capability_inventory_are_independent_of_the_change_base(
    monkeypatch,
):
    """Missing decisions and stale predecessor or pin cannot authorize capability removal."""
    args = argparse.Namespace(mode="release", initial_release=False)
    report = measurement()
    baseline = {
        "schema": 1,
        "name": "demo",
        "tag": "v0.9.0",
        "revision": "123",
        "wheel": "a" * 64,
        "inventory": "b" * 64,
        "capabilities": ["old"],
        "dispositions": {"old": "Replaced by new."},
    }

    def lookup(change, valid=True):
        raw = json.dumps({**baseline, **change})
        monkeypatch.setenv("MCP_DISPATCH_BASELINE", raw)
        monkeypatch.setenv(
            "MCP_DISPATCH_BASELINE_SHA256",
            hashlib.sha256(raw.encode()).hexdigest() if valid else "wrong",
        )
        return _baseline.history(args, ["new"], report, [])

    result = lookup({})
    assert result["added"] == ["new"] and result["removed"] == ["old"]
    change: dict[str, Any]
    for change in (
        {"schema": 2},
        {"revision": "abc"},
        {"wheel": "!"},
        {"capabilities": ["same", "same"]},
        {"dispositions": {}},
    ):
        assert lookup(change) is None
    assert lookup({}, False) is None
    args.initial_release = True
    problems: list[str] = []
    assert _baseline.history(args, [], report, problems)["initial"] and problems
    with pytest.raises(TypeError):
        _review._encode(Path("not-serializable"))


def test_group_selection_cannot_turn_a_declared_plugin_into_a_plain_library(tmp_path):
    """Selecting an absent group must not skip the scenario requirement."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname="demo"\n[project.entry-points."mcp_dispatch.plugins"]\nentry="pkg:Plugin"\n',
        encoding="utf-8",
    )
    args = cli._parser().parse_args(["check", "package", "--group", "absent"])
    with pytest.raises(ValueError, match="group"):
        _review._selection(tmp_path, args)
    args.group = None
    selection = _review._selection(tmp_path, args)
    assert selection["entries"] == {"entry": "pkg:Plugin"}
    assert selection["distribution"] == "demo" and selection["provider"] is None


def test_tooling_uses_the_callers_default_plugin_group(tmp_path):
    """A host can supply its own group without importing the runtime registry."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--group")
    parser.add_argument("--host")
    tooling.check_options(parser, default_group="lab.plugins")
    (tmp_path / "pyproject.toml").write_text(
        '[project.entry-points."lab.plugins"]\nnotes="demo:Plugin"\n',
        encoding="utf-8",
    )
    args = parser.parse_args(["package"])
    selection = _review._selection(tmp_path, args)
    assert selection and selection["group"] == "lab.plugins"
    assert selection["entries"] == {"notes": "demo:Plugin"}


def test_tooling_requires_a_measured_mode_before_starting_a_check(package, capsys):
    """Bare host inspection belongs to the CLI, outside package measurement."""
    for args in (argparse.Namespace(), argparse.Namespace(mode="other")):
        assert tooling.check(args) == 2
    package.assert_not_called()
    out, err = capsys.readouterr()
    assert not out and "check package" in err


def test_a_refused_only_workflow_does_not_prove_a_capability(tmp_path):
    """An expected refusal counts as a case, but each capability also needs success."""
    row = scenario_row("read", "get", "refused")
    data = {
        "expected": [["demo", "read"]],
        "assigned": None,
        "problems": [],
        "rows": [row],
    }
    for name in ("plan", "observed"):
        (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")
    problems: list[str] = []
    assert _review._workflows(tmp_path, {}, problems) == [row]
    assert "successful" in problems[0]


def test_an_inventory_needs_the_static_result_unit_clocks_and_measured_origins(
    monkeypatch,
):
    """Missing measurements block release even if the remaining rows are green."""
    release = {"name": "mcp-dispatch"}
    evidence = {
        "inventory_digest": "a" * 64,
        "lock_digest": "b" * 64,
        "wheel_digest": "c" * 64,
        "providers": {"pytest": "9.2.0"},
        "resources": {},
        "origins": {"demo": "/site/demo.py"},
        "integration_seconds": 1.0,
        "total_seconds": 1.5,
        "mutation_sites": 0,
        "mutation_seconds": 0.0,
        "incomplete": (),
        "release": release,
    }
    unit = {
        "id": "demo",
        "source_lines": 10,
        "unit_seconds": 1.0,
        "total_seconds": 1.0,
        "line_coverage": 100,
        "branch_coverage": 100,
        "diff_coverage": 100,
    }
    tests = (
        {
            "id": "tests/test_standard.py::test_standard",
            "duration": 0.3,
            "suite": "static",
            "unit": None,
            "outcome": "passed",
        },
        {
            "id": "tests/test_demo.py::test_it",
            "duration": 0.2,
            "suite": "unit",
            "unit": "demo",
            "outcome": "passed",
        },
    )
    report = replace(measurement(), units=(unit,), tests=tests, evidence=evidence)
    assert _baseline.complete(report)
    for name in evidence.keys() - {"release"}:
        part = evidence.copy()
        del part[name]
        assert not _baseline.complete(replace(report, evidence=part)), name
    assert not _baseline.complete(replace(report, tests=tests[1:]))
    assert not _baseline.complete(
        replace(report, units=(dict(unit, unit_seconds=None),))
    )
    args = argparse.Namespace(mode="release")
    problems: list[str] = []
    for key in ("BOOTSTRAP", "FIXTURES"):
        monkeypatch.delenv(f"MCP_DISPATCH_{key}_SHA256", raising=False)
    _baseline.verification(args, report, problems)
    assert problems
    for key in ("BOOTSTRAP", "FIXTURES"):
        monkeypatch.setenv(f"MCP_DISPATCH_{key}_SHA256", "b" * 64)
    problems.clear()
    assert _baseline.verification(args, report, problems)["bootstrap"] == "b" * 64
    assert not problems


def test_review_reports_unexercised_actions_and_skills_as_advisories(tmp_path):
    """Unexercised registered surface is surfaced as advisory data without failing."""
    record = {
        "expected": [["demo", "read"]],
        "assigned": None,
        "problems": [],
        "rows": [scenario_row("read", "get", "read")],
        "registered": {
            "actions": ["memory/edit", "memory/read"],
            "skills": ["keep-notes"],
        },
        "exercised": {"actions": ["memory/read"], "skills": []},
    }
    (tmp_path / "observed").write_text(json.dumps(record), encoding="utf-8")
    surface = _review._surface_coverage(tmp_path)
    assert surface == {
        "registered_actions": ["memory/edit", "memory/read"],
        "registered_skills": ["keep-notes"],
        "unexercised_actions": ["memory/edit"],
        "unexercised_skills": ["keep-notes"],
    }
    out: dict[str, Any] = {"verdict": "pass", "problems": []}
    _review._attach_surface(out, surface)
    assert out["verdict"] == "pass" and out["problems"] == []
    assert out["advisories"] == [
        "Unexercised actions: memory/edit",
        "Unexercised skills: keep-notes",
    ]
