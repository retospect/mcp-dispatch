"""Observe the installed provider during the measured pytest run."""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import check, cli
from mcp_dispatch._scenarios import observe
from mcp_dispatch.dispatch import Dispatch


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


class Workflows:
    """Collect IDs before a fixture starts and record calls from the same run."""

    def __init__(self, selection: dict[str, str]) -> None:
        self.selection = selection
        self.output = Path(selection["output"])
        self.problems: list[str] = []
        self.rows: list[dict[str, object]] = []
        self.plan: list[tuple[str, str]] = []
        self.assigned: str | None = None

    def _host(self, module: Any) -> Dispatch:
        if host := self.selection.get("host"):
            return cli.load(host, self.selection["group"])
        selected = getattr(module, "dispatch", None)
        if isinstance(selected, Dispatch):
            return selected
        return cli.load(None, self.selection["group"])

    def _setup(self, session: pytest.Session) -> None:
        module, cases, make = _provider(self.selection["provider"])
        self.cases: Mapping[tuple[str, str], Callable[..., None]] = cases
        self.make = make
        for capability, case in cases:
            if not all(isinstance(s, str) and s.strip() for s in (capability, case)):
                raise ValueError("Invalid scenario identity.")
            self.plan.append((capability, case))
        self.dispatch = self._host(module)
        if not check.plugins(self.dispatch.registry):
            self.problems.append("Register the selected host's plugins.")
        if check.problems(self.dispatch):
            self.problems.append(
                "Run the bare host check and repair installed examples and help."
            )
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
        }
        with (self.output / name).open("x", encoding="utf-8") as handle:
            json.dump(record, handle, allow_nan=False)

    def record(self, row: dict[str, object], test: str | None) -> None:
        key = (row["capability"], row["case"])
        if key in self.plan:
            self.rows.append({**row, "test": test})

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item
    ) -> Generator[None, object, object]:
        with observe(lambda row: self.record(row, item.nodeid)):
            return (yield)

    def pytest_sessionfinish(self) -> None:
        if not self.problems and not self.assigned and not self.rows:
            with observe(lambda row: self.record(row, None)):
                try:
                    check.check_scenarios(self.dispatch, self.cases, self.make)
                except Exception as exc:
                    self.problems.append(
                        f"Repair the workflow fixture ({type(exc).__name__})."
                    )
        self._save("observed")
