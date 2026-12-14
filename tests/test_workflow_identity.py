"""Only the planned workflow can supply evidence for an installed capability."""

from contextlib import contextmanager
from importlib.metadata import EntryPoint, PackageNotFoundError
from sysconfig import get_path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mcp_dispatch import Dispatch, _scenarios, _workflows, cli
from mcp_dispatch.check import check_scenarios
from tests import test_scenarios as fixture

KEY = ("identity", "read")
TEST = "tests/test_scenarios.py::test_installed_scenarios"


def read(send, state):
    (row,) = send("get", {"path": "memory/read", "target": "A"})
    assert row.status == "read" and "A" in state.notes


@pytest.fixture
def selection(tmp_path, monkeypatch):
    monkeypatch.setattr(fixture, "scenarios", ({KEY: read}, fixture.make))
    return {
        "provider": "tests.test_scenarios:scenarios",
        "distribution": "demo",
        "group": "demo.plugins",
        "entries": {},
        "host": None,
        "output": str(tmp_path),
    }


def plan(selection, assigned=True):
    plugin = _workflows.Workflows(selection)
    items = [SimpleNamespace(nodeid=TEST)] if assigned else []
    plugin.pytest_collection_finish(SimpleNamespace(items=items))
    return plugin


@contextmanager
def observe_test(plugin, name=TEST):
    protocol = plugin.pytest_runtest_protocol(SimpleNamespace(nodeid=name))
    next(protocol)
    try:
        yield
    finally:
        with pytest.raises(StopIteration):
            next(protocol)


@pytest.mark.parametrize("change", ["dispatch", "case", "fixture", "assignment"])
def test_a_substitute_cannot_run_under_the_declared_ids(selection, change):
    """Check all four identities before entering the fixture or recording a row."""
    plugin = plan(selection)
    host = Dispatch() if change == "dispatch" else fixture.dispatch
    cases, make = fixture.scenarios
    if change == "case":
        cases[KEY] = Mock(wraps=read)
    if change == "fixture":
        make = Mock(wraps=make)
    name = "tests/test_other.py::test_other" if change == "assignment" else TEST
    with observe_test(plugin, name), pytest.raises(ValueError):
        check_scenarios(host, cases, make)
    plugin.pytest_sessionfinish()
    assert plugin.problems and not plugin.rows
    if isinstance(workflow := cases[KEY], Mock):
        workflow.assert_not_called()
    if isinstance(make, Mock):
        make.assert_not_called()


def test_a_duplicate_is_refused_before_the_second_execution(selection):
    """A repeated test-side call cannot create a second execution for the case."""
    plugin = plan(selection)
    with observe_test(plugin):
        check_scenarios(fixture.dispatch, *fixture.scenarios)
        with pytest.raises(ValueError):
            check_scenarios(fixture.dispatch, *fixture.scenarios)
    plugin.pytest_sessionfinish()
    assert plugin.problems and len(plugin.rows) == 1


def test_a_helper_test_cannot_displace_the_unassigned_runner(selection, monkeypatch):
    """Unrelated helper cases do not count toward the installed workflow ledger."""
    plugin = plan(selection, assigned=False)
    test = "tests/test_other.py::test_other"
    helpers = {("helper", "read"): read}
    assert plugin._select(test, fixture.dispatch, helpers, fixture.make) is False
    record = Mock(wraps=plugin.record)
    monkeypatch.setattr(plugin, "record", record)
    with observe_test(plugin, name=test):
        (row,) = check_scenarios(fixture.dispatch, helpers, fixture.make)
    assert row["outcome"] == "passed"
    record.assert_not_called()
    plugin.pytest_sessionfinish()
    record.assert_called_once()
    assert not plugin.problems and len(plugin.rows) == 1
    assert plugin.rows[0]["test"] is None and plugin.rows[0]["case"] == "read"


def test_an_unassigned_case_cannot_be_claimed_by_an_unplanned_test(selection):
    """Prevent unrelated test IDs from silently taking over scheduled cases."""
    plugin = plan(selection, assigned=False)
    with observe_test(plugin), pytest.raises(ValueError):
        check_scenarios(fixture.dispatch, *fixture.scenarios)
    plugin.pytest_sessionfinish()
    assert plugin.problems and not plugin.rows


def test_an_unasserted_call_cannot_pass_as_a_workflow():
    """A send must be accompanied by assertions about the observed behavior."""

    def unverified(send, state):
        send("get", {"path": "memory/read", "target": "A"})

    assert _scenarios._assertions(unverified, set()) is False
    (row,) = check_scenarios(fixture.dispatch, {KEY: unverified}, fixture.make)
    assert row["outcome"] == "failed"
    assert "assert" in str(row["reason"])


def test_an_assertion_can_live_in_a_called_helper():
    """Reusable ordinary assertions remain usable across different cases."""

    def via_helper(send, state):
        read(send, state)

    (row,) = check_scenarios(fixture.dispatch, {KEY: via_helper}, fixture.make)
    assert row["outcome"] == "passed"


@pytest.mark.parametrize(
    "change", ["none", "missing", "extra", "renamed", "wrong-target", "wrong-class"]
)
def test_manifest_and_installed_classes_must_match(selection, monkeypatch, change):
    """A test-only dispatch cannot stand in for the selected installed plugin."""
    group = selection["group"]
    target = "tests.test_scenarios:Memory"
    name = "other" if change == "renamed" else "memory"
    spec = "tests.test_scenarios:Todo" if change == "wrong-target" else target
    entries = [EntryPoint(name=name, value=spec, group=group)]
    selection["entries"] = {"memory": target}
    if change == "extra":
        entries.append(EntryPoint(name="extra", value=target, group=group))
    if change == "wrong-class":
        selection["entries"]["memory"] = "tests.test_scenarios:Todo"
        entries = [
            EntryPoint(name=name, value="tests.test_scenarios:Todo", group=group)
        ]
    installed = SimpleNamespace(entry_points=[] if change == "missing" else entries)
    monkeypatch.setattr(_workflows, "distribution", lambda _: installed, raising=False)
    plugin = plan(selection)
    assert bool(plugin.problems) == (change != "none")


@pytest.mark.parametrize("mode", ["package", "release"])
def test_only_package_mode_can_fall_back_to_declared_source_entries(
    mode, selection, monkeypatch
):
    """A missing installation must hold release even when the source plugin works."""

    def missing(name):
        raise PackageNotFoundError(name)

    monkeypatch.setattr(_workflows, "distribution", missing)
    monkeypatch.delattr(fixture, "dispatch")
    selection.update(mode=mode, entries={"memory": "tests.test_scenarios:Memory"})
    plugin = plan(selection, assigned=False)
    if mode == "release":
        assert plugin.problems
    else:
        assert not plugin.problems
        assert type(plugin.dispatch.registry.package("memory").plugin) is fixture.Memory


def test_the_configured_host_must_register_the_declared_plugin(selection, monkeypatch):
    """A provider's dispatch cannot mask a missing plugin in the selected host."""
    selection.update(
        host="demo:dispatch", entries={"memory": "tests.test_scenarios:Memory"}
    )
    entry = EntryPoint(
        name="memory", value="tests.test_scenarios:Memory", group=selection["group"]
    )
    monkeypatch.setattr(
        _workflows, "distribution", lambda _: SimpleNamespace(entry_points=[entry])
    )
    empty = Dispatch(skill_search="words", builtin_skills=False)
    monkeypatch.setattr(cli, "load", lambda *_: empty)
    plugin = plan(selection)
    assert plugin.dispatch is empty and plugin.problems


@pytest.mark.parametrize("form", ["partial", "object"])
def test_ordinary_assertions_work_in_other_callable_forms(form):
    """Wrapping a workflow does not lose its call or assertion."""
    from functools import partial

    class Reader:
        def __call__(self, send, fixture):
            read(send, fixture)

    case = partial(read) if form == "partial" else Reader()
    (row,) = check_scenarios(fixture.dispatch, {KEY: case}, fixture.make)
    assert row["outcome"] == "passed"


def test_release_rejects_checkout_metadata(selection, monkeypatch, tmp_path):
    """Matching declarations and class identity cannot authorize checkout metadata."""
    target = "tests.test_scenarios:Memory"
    selection.update(mode="release", entries={"memory": target})
    point = EntryPoint(name="memory", value=target, group=selection["group"])
    installed = SimpleNamespace(
        entry_points=[point], locate_file=lambda name: tmp_path / name
    )
    monkeypatch.setattr(_workflows, "distribution", lambda _: installed)
    assert plan(selection).problems


@pytest.mark.parametrize("target", ["pytest:Config", "tests.test_scenarios:Memory"])
def test_only_installed_modules_can_supply_release_plugins(
    selection, monkeypatch, target
):
    """The module referenced by valid metadata must also have an installed origin."""
    selection.update(mode="release", entries={"example": target})
    point = EntryPoint(name="example", value=target, group=selection["group"])
    installed = SimpleNamespace(
        entry_points=[point], locate_file=lambda name: get_path("purelib")
    )
    monkeypatch.setattr(_workflows, "distribution", lambda _: installed)
    if target.startswith("pytest:"):
        assert _workflows._entries(selection) == [point]
    else:
        with pytest.raises(ValueError, match="installation"):
            _workflows._entries(selection)
