"""Observe the installed provider during the measured pytest run."""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Generator, Mapping
from functools import partial
from importlib.metadata import EntryPoint, PackageNotFoundError, distribution
from pathlib import Path
from sysconfig import get_path
from typing import Any

import pytest

from mcp_dispatch import check
from mcp_dispatch._execution import Outcome
from mcp_dispatch._scenarios import Case, Key, Make, _inventory, observe
from mcp_dispatch.dispatch import Dispatch
from mcp_dispatch.registry import Bound


def pytest_configure(config: pytest.Config) -> None:
    raw = json.loads(os.environ.pop("MCP_DISPATCH_OBSERVATIONS"))
    config.pluginmanager.register(Workflows(raw), "dispatch-workflows")


def _provider(spec: str) -> tuple[Any, Any, Any]:
    module, _, name = spec.partition(":")
    if not name or not module.startswith("tests."):
        raise ValueError("Provide a test module and attribute.")
    imported = importlib.import_module(module)
    path = Path(imported.__file__ or "").resolve()
    root = Path.cwd() / "tests"
    if root.is_symlink() or not path.is_relative_to(root):
        raise ValueError("Select the provider from the test snapshot.")
    cases, make = getattr(imported, name)
    if not isinstance(cases, Mapping) or not cases or not callable(make):
        raise ValueError("Supply cases and a fixture factory.")
    return imported, cases, make


def _entries(selection: Mapping[str, Any]) -> list[EntryPoint]:
    """Only a source check may lack the candidate's installed metadata."""
    expected = selection.get("entries")
    if not expected:
        return []
    group = selection["group"]
    try:
        candidate = distribution(selection["distribution"])
    except PackageNotFoundError:
        if selection.get("mode") != "package":
            raise
        return [
            EntryPoint(name=name, value=target, group=group)
            for name, target in expected.items()
        ]
    points = [p for p in candidate.entry_points if p.group == group]
    if len(points) != len(expected) or {p.name: p.value for p in points} != expected:
        raise ValueError("Restore the distribution's declared plugin entries.")
    if selection.get("mode") == "release":
        site = Path(get_path("purelib")).resolve()
        if Path(str(candidate.locate_file(""))).resolve() != site:
            raise ValueError("Read plugin metadata from the installed distribution.")
        for point in points:
            module = importlib.import_module(point.module)
            if not module.__file__ or not Path(
                module.__file__
            ).resolve().is_relative_to(site):
                raise ValueError(f"Load {point.name} from the installation.")
    return points


def _load_host(host: str) -> Dispatch:
    module, _, name = host.partition(":")
    if not module or not name:
        raise ValueError(f'host is "<module>:<name>"; got {host!r}')
    found = getattr(importlib.import_module(module), name)
    if not isinstance(found, Dispatch) and callable(found):
        found = found()
    if not isinstance(found, Dispatch):
        raise ValueError(f"{host} is not a Dispatch, nor a function that returns one")
    return found


class Workflows:
    """Collect IDs before a fixture starts and record calls from the same run."""

    def __init__(self, selection: dict[str, Any]) -> None:
        self.selection = selection
        self.output = Path(selection["output"])
        self.problems: list[str] = []
        self.rows: list[dict[str, object]] = []
        self.plan: list[Key] = []
        self.started: set[Key] = set()
        self.assigned: str | None = None
        self.registered: dict[str, list[str]] = {"actions": [], "skills": []}
        self.exercised_actions: set[str] = set()
        self.exercised_skills: set[str] = set()

    def _host(self, module: Any, entries: list[EntryPoint]) -> Dispatch:
        if host := self.selection.get("host"):
            return _load_host(host)
        selected = getattr(module, "dispatch", None)
        if isinstance(selected, Dispatch):
            return selected
        dispatch = Dispatch(group=self.selection["group"])
        dispatch.find_plugins()
        for entry in entries:
            if self.selection.get("mode") == "package" and entry.dist is None:
                dispatch.add(entry.name, entry.load())
        return dispatch

    def _setup(self, session: pytest.Session) -> None:
        module, cases, make = _provider(self.selection["provider"])
        self.cases = _inventory(cases)
        self.make = make
        self.plan = list(self.cases)
        entries = _entries(self.selection)
        self.dispatch = self._host(module, entries)
        for entry in entries:
            package = self.dispatch.registry.packages.get(entry.name)
            if package is None or type(package.plugin) is not entry.load():
                self.problems.append(f"Register the declared plugin {entry.name}.")
        if not check.plugins(self.dispatch.registry):
            self.problems.append("Register the selected host's plugins.")
        if check.problems(self.dispatch):
            self.problems.append(
                "Run the bare host check and repair installed examples and help."
            )
        reg_actions: list[str] = []
        for pkg in sorted(check.plugins(self.dispatch.registry), key=lambda p: p.name):
            reg_actions.extend(sorted(a.path for a in pkg.actions.values()))
            if pkg.search is not None:
                reg_actions.append(f"search:{pkg.name}")
        reg_skills = sorted(
            skill.name
            for skill in self.dispatch.registry.skills.values()
            if skill.package != self.dispatch.registry.builtin_skills
        )
        self.registered = {"actions": sorted(reg_actions), "skills": reg_skills}
        owner = Path(module.__file__).resolve().relative_to(Path.cwd()).as_posix()
        candidate = owner + "::test_installed_scenarios"
        if any(item.nodeid == candidate for item in session.items):
            self.assigned = candidate

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: pytest.Session) -> None:
        try:
            self._setup(session)
        except Exception as exc:
            self.problems.append(
                f"Repair the installed host or scenario provider ({type(exc).__name__})."
            )
        self._save("plan")

    def _save(self, name: str) -> None:
        record = {
            "expected": self.plan,
            "assigned": self.assigned,
            "problems": self.problems,
            "rows": self.rows,
            "registered": self.registered,
            "exercised": {
                "actions": sorted(self.exercised_actions),
                "skills": sorted(self.exercised_skills),
            },
        }
        with (self.output / name).open("x", encoding="utf-8") as handle:
            json.dump(record, handle, allow_nan=False)

    def _select(
        self,
        test: str | None,
        dispatch: Dispatch,
        selected: Mapping[Key, Case],
        make: Make,
    ) -> bool:
        """Reserve each planned implementation once before any fixture starts."""
        planned = selected.keys() & self.cases.keys()
        if not planned:
            return False
        if (
            self.assigned != test
            or dispatch is not self.dispatch
            or make is not self.make
            or self.started.intersection(planned)
            or any(self.cases[key] is not selected[key] for key in planned)
        ):
            reason = "Use each declared workflow, fixture and host once in its assigned runner."
            self.problems.append(reason)
            raise ValueError(reason)
        self.started.update(planned)
        return True

    def _record_call(self, executed: tuple[Bound, ...], outcome: Outcome) -> None:
        if outcome.status not in ("read", "committed"):
            return
        builtin_get = (
            f"{self.dispatch.registry.builtin_skills}/get"
            if self.dispatch.registry.builtin_skills
            else None
        )
        for one in executed:
            action = one.action
            if action.search:
                self.exercised_actions.add(f"search:{action.package}")
            else:
                self.exercised_actions.add(action.path)
                if (
                    action.path == builtin_get
                    and outcome.status == "read"
                    and isinstance(name := one.params.get("name"), str)
                ):
                    self.exercised_skills.add(name)

    def record(self, row: dict[str, object], test: str | None) -> None:
        key = (row["capability"], row["case"])
        if key in self.plan:
            self.rows.append({**row, "test": test})

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        if self.problems:
            return (yield)
        with observe(
            lambda row: self.record(row, item.nodeid),
            select=partial(self._select, item.nodeid),
            on_call=self._record_call,
        ):
            return (yield)

    def pytest_sessionfinish(self) -> None:
        if not self.problems and not self.assigned and not self.rows:
            with observe(
                lambda row: self.record(row, None),
                select=partial(self._select, None),
                on_call=self._record_call,
            ):
                try:
                    check.check_scenarios(self.dispatch, self.cases, self.make)
                except Exception as exc:
                    self.problems.append(
                        f"Repair the workflow fixture ({type(exc).__name__})."
                    )
        self._save("observed")
