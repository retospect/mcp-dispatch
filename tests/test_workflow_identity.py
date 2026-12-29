"""Only the planned workflow can supply evidence for an installed capability."""

from contextlib import contextmanager
from importlib.metadata import EntryPoint, PackageNotFoundError
from sysconfig import get_path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mcp_dispatch import Dispatch, _scenarios, _workflows
from mcp_dispatch.check import check_scenarios
from tests import test_scenarios as fixture

KEY = ("identity", "read")
TEST = "tests/test_scenarios.py::test_installed_scenarios"
MEMORY_TARGET = "tests.test_scenarios:Memory"
TODO_TARGET = "tests.test_scenarios:Todo"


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


def test_assertions_accept_explicit_assertions_and_reject_non_assertion_calls():
    """Accept pytest.raises/fail and assert_* helpers; reject checkout() and constant asserts."""

    def with_raises(send, state):
        with pytest.raises(KeyError):
            _ = state.notes["missing"]

    def with_fail(send, state):
        if not state.notes:
            pytest.fail("missing")

    def with_attr_assert(send, state):
        state.assert_valid()

    def with_unittest_assert(send, state):
        state.assertEqual(state.notes, {})

    def non_assertion_checkout(send, state):
        state.checkout()

    def non_assertion_check(send, state):
        state.check_balance()

    def vacuous_true(send, state):
        assert True

    def vacuous_compare(send, state):
        assert 1 == 1

    def vacuous_compound(send, state):
        assert not False and (1 + 1 == 2)

    assert _scenarios._assertions(with_raises, set()) is True
    assert _scenarios._assertions(with_fail, set()) is True
    assert _scenarios._assertions(with_attr_assert, set()) is True
    assert _scenarios._assertions(with_unittest_assert, set()) is True
    assert _scenarios._assertions(non_assertion_checkout, set()) is False
    assert _scenarios._assertions(non_assertion_check, set()) is False
    assert _scenarios._assertions(vacuous_true, set()) is False
    assert _scenarios._assertions(vacuous_compare, set()) is False
    assert _scenarios._assertions(vacuous_compound, set()) is False


def test_workflow_coverage_tracks_executed_actions_search_and_excludes_unstarted(
    selection, monkeypatch
):
    """Surface coverage credits resolved executed actions/search and ignores unstarted/unknown."""

    def workflow(send, state):
        # Unknown path: must NOT be credited
        (bad,) = send("get", {"path": "memory/unknown"})
        assert bad.status == "refused"
        # Preflight-failed write batch: memory/edit is unstarted, must NOT be credited
        first, second = send(
            "create",
            {
                "calls": [
                    {
                        "path": "memory/edit",
                        "target": "A",
                        "old": "red",
                        "new": "blue",
                    },
                    {"path": "memory/unknown"},
                ]
            },
        )
        assert first.status == "unstarted" and second.status == "refused"
        # Real read + real search: MUST be credited
        (ok,) = send("get", {"path": "memory/read", "target": "A"})
        assert ok.status == "read"
        (found,) = send("search", {"q": "solstice", "t": "package-file"})
        assert found.status == "read"

    monkeypatch.setattr(fixture, "scenarios", ({KEY: workflow}, fixture.make))
    plugin = plan(selection, assigned=False)
    plugin.pytest_sessionfinish()
    assert not plugin.problems
    assert "search:package-file" in plugin.registered["actions"]
    assert "memory/read" in plugin.exercised_actions
    assert "search:package-file" in plugin.exercised_actions
    assert "memory/unknown" not in plugin.exercised_actions
    assert "memory/edit" not in plugin.exercised_actions


def test_workflow_coverage_credits_bare_id_routed_reads(selection, monkeypatch):
    """Bare-ID get calls credit the resolved plugin's get action via Bound execution."""
    from mcp_dispatch import GET, Host, Outcome, Plugin, action

    class Books(Plugin):
        """Books catalog."""

        @action(GET)
        def get(self, call, *, id: str) -> str:
            """Read a book.

            Args:
                id: Book id, e.g. "bk1".

            Returns:
                Book text.

            Example:
                get {"path": "book/get", "id": "bk1"}
            """
            return f"book:{id}"

    routed = Dispatch(skill_search="words", builtin_skills=False)
    routed.add("book", Books)
    routed.registry.register_get("book", codes=["bk"])

    @contextmanager
    def make_books():
        host = Host(
            lambda _t, _p: True,
            lambda _b: None,
            lambda b: Outcome("read", b.invoke(None)),
        )
        yield host, None

    def read_bare(send, _state):
        (res,) = send("get", {"id": "bk42"})
        assert res.status == "read" and res.payload == "book:bk42"

    monkeypatch.setattr(fixture, "dispatch", routed)
    monkeypatch.setattr(fixture, "scenarios", ({KEY: read_bare}, make_books))
    plugin = plan(selection, assigned=False)
    plugin.pytest_sessionfinish()
    assert not plugin.problems
    assert "book/get" in plugin.exercised_actions


def test_workflow_coverage_excludes_refused_unknown_and_separates_search_action(
    selection, monkeypatch
):
    """Refused/unknown outcomes are not credited; @action('search') != @searches."""
    from mcp_dispatch import CREATE, GET, Host, Outcome, Plugin, action, searches

    class Dual(Plugin):
        """Action named search plus a search provider."""

        @action(GET)
        def search(self, call, *, q: str) -> str:
            """Ordinary action named search.

            Args:
                q: Word, e.g. "x".

            Returns:
                Match.

            Example:
                get {"path": "dual/search", "q": "x"}
            """
            return q

        @action(CREATE)
        def write(self, call, *, v: str) -> str:
            """Write value.

            Args:
                v: Value, e.g. "a".

            Returns:
                Written value.

            Example:
                create {"path": "dual/write", "v": "a"}
            """
            return v

        @searches(kinds=["dual"])
        def find(self, call, *, q: str) -> str:
            """Find dual items.

            Args:
                q: Word, e.g. "x".

            Returns:
                Matches.

            Example:
                search {"q": "x", "t": "dual"}
            """
            return q

    dual_dispatch = Dispatch(skill_search="words", builtin_skills=False)
    dual_dispatch.add("dual", Dual)

    @contextmanager
    def make_dual():
        def run(bound):
            if bound.action.search:
                return Outcome("refused", error="Forbidden")
            if bound.tool.writes:
                return Outcome("unknown", retry="reconcile")
            return Outcome("read", bound.invoke(None))

        yield Host(lambda _t, _p: True, lambda _b: None, run), None

    def run_dual(send, _state):
        (r1,) = send("get", {"path": "dual/search", "q": "x"})
        (r2,) = send("search", {"q": "x", "t": "dual"})
        (r3,) = send("create", {"path": "dual/write", "v": "a"})
        assert r1.status == "read" and r2.status == "refused" and r3.status == "unknown"

    monkeypatch.setattr(fixture, "dispatch", dual_dispatch)
    monkeypatch.setattr(fixture, "scenarios", ({KEY: run_dual}, make_dual))
    plugin = plan(selection, assigned=False)
    plugin.pytest_sessionfinish()
    assert not plugin.problems
    assert {"dual/search", "dual/write", "search:dual"} <= set(
        plugin.registered["actions"]
    )
    assert "dual/search" in plugin.exercised_actions
    assert "search:dual" not in plugin.exercised_actions
    assert "dual/write" not in plugin.exercised_actions


def test_workflow_coverage_uses_post_normalization_and_per_provider_search_results(
    selection, monkeypatch
):
    """Mismatched write outcomes and failing combined-search providers are not credited."""
    from mcp_dispatch import CREATE, Host, Outcome, Plugin, action, searches

    class BadSearch(Plugin):
        """Failing search provider."""

        @searches(kinds=["bad"])
        def find(self, call, *, q: str) -> str:
            """Fail on search.

            Args:
                q: Word, e.g. "x".

            Returns:
                Never returns.

            Example:
                search {"q": "x", "t": "bad"}
            """
            raise RuntimeError("provider down")

    class GoodSearch(Plugin):
        """Working search provider and write action."""

        @searches(kinds=["good"])
        def find(self, call, *, q: str) -> str:
            """Find good items.

            Args:
                q: Word, e.g. "x".

            Returns:
                Matches.

            Example:
                search {"q": "x", "t": "good"}
            """
            return f"hit:{q}"

        @action(CREATE)
        def put(self, call, *, v: str) -> str:
            """Write a value.

            Args:
                v: Value, e.g. "a".

            Returns:
                Written value.

            Example:
                create {"path": "good/put", "v": "a"}
            """
            return v

    combo = Dispatch(skill_search="words", builtin_skills=False)
    combo.add("bad", BadSearch)
    combo.add("good", GoodSearch)

    @contextmanager
    def make_combo():
        def run(bound):
            if bound.tool.writes:
                # Invalid status for a write; _execution normalizes to unknown/reconcile
                return Outcome("read", "wrong-status")
            return Outcome("read", bound.invoke(None))

        yield Host(lambda _t, _p: True, lambda _b: None, run), None

    def run_combo(send, _state):
        (searched,) = send("search", {"q": "x"})
        (written,) = send("create", {"path": "good/put", "v": "a"})
        assert searched.status == "read" and written.status == "unknown"

    monkeypatch.setattr(fixture, "dispatch", combo)
    monkeypatch.setattr(fixture, "scenarios", ({KEY: run_combo}, make_combo))
    plugin = plan(selection, assigned=False)
    plugin.pytest_sessionfinish()
    assert not plugin.problems
    assert "search:good" in plugin.exercised_actions
    assert "search:bad" not in plugin.exercised_actions
    assert "good/put" not in plugin.exercised_actions


@pytest.mark.parametrize(
    "change", ["none", "missing", "extra", "renamed", "wrong-target", "wrong-class"]
)
def test_manifest_and_installed_classes_must_match(selection, monkeypatch, change):
    """A test-only dispatch cannot stand in for the selected installed plugin."""
    group = selection["group"]
    name = "other" if change == "renamed" else "memory"
    spec = TODO_TARGET if change in {"wrong-target", "wrong-class"} else MEMORY_TARGET
    selection["entries"] = {
        "memory": TODO_TARGET if change == "wrong-class" else MEMORY_TARGET
    }
    entries = [EntryPoint(name=name, value=spec, group=group)]
    if change == "extra":
        entries.append(EntryPoint(name="extra", value=MEMORY_TARGET, group=group))
    if change == "missing":
        entries.clear()
    installed = SimpleNamespace(entry_points=entries)
    monkeypatch.setattr(_workflows, "distribution", lambda _: installed)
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
    selection.update(mode=mode, entries={"memory": MEMORY_TARGET})
    plugin = plan(selection, assigned=False)
    if mode == "release":
        assert plugin.problems
    else:
        assert not plugin.problems
        assert type(plugin.dispatch.registry.package("memory").plugin) is fixture.Memory


def installed_plugin(selection, monkeypatch, name, target, root=None):
    selection["entries"] = {name: target}
    point = EntryPoint(name=name, value=target, group=selection["group"])
    installed = SimpleNamespace(entry_points=[point], locate_file=lambda _: root)
    monkeypatch.setattr(_workflows, "distribution", lambda _: installed)
    return point


def test_the_configured_host_must_register_the_declared_plugin(selection, monkeypatch):
    """A provider's dispatch cannot mask a missing plugin in the selected host."""
    selection["host"] = "demo:dispatch"
    installed_plugin(selection, monkeypatch, "memory", MEMORY_TARGET)
    empty = Dispatch(skill_search="words", builtin_skills=False)
    monkeypatch.setattr(_workflows, "_load_host", lambda *_: empty)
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
    selection["mode"] = "release"
    installed_plugin(selection, monkeypatch, "memory", MEMORY_TARGET, tmp_path)
    with pytest.raises(ValueError, match="installed distribution"):
        _workflows._entries(selection)


@pytest.mark.parametrize("target", ["pytest:Config", MEMORY_TARGET])
def test_only_installed_modules_can_supply_release_plugins(
    selection, monkeypatch, target
):
    """The module referenced by valid metadata must also have an installed origin."""
    selection["mode"] = "release"
    point = installed_plugin(
        selection, monkeypatch, "example", target, get_path("purelib")
    )
    if target.startswith("pytest:"):
        assert _workflows._entries(selection) == [point]
    else:
        with pytest.raises(ValueError, match="installation"):
            _workflows._entries(selection)
