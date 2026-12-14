"""Run installed workflows in the caller's test process and record ordered evidence."""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import AbstractContextManager as ContextManager
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from textwrap import dedent
from time import perf_counter
from typing import Any

from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch.dispatch import Dispatch

type Key = tuple[str, str]
type Case = Callable[..., None]
type Make = Callable[[], ContextManager[tuple[Host, Any]]]
type Row = dict[str, object]
type Emit = Callable[[Row], None]

type Select = Callable[[Dispatch, Mapping[Key, Case], Make], bool]

_observer: ContextVar[tuple[Emit, Select | None] | None] = ContextVar(
    "scenario_observer", default=None
)


@contextmanager
def observe(emit: Emit, *, select: Select | None = None) -> Iterator[None]:
    """Let the test harness retain traces from the test it is already measuring."""
    token = _observer.set((emit, select))
    try:
        yield
    finally:
        _observer.reset(token)


def _digest(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _decision(outcome: Outcome) -> Row:
    return {
        "status": outcome.status,
        "error": outcome.error,
        "retry": outcome.retry,
        "receipt_digest": _digest(outcome.receipt) if outcome.receipt else None,
    }


def _location(exc: Exception) -> str:
    """Identify a failed assertion without copying messages or local values."""
    frame = exc.__traceback__
    if frame is None:
        return type(exc).__name__
    while frame.tb_next:
        frame = frame.tb_next
    file = Path(frame.tb_frame.f_code.co_filename).name
    return f"{type(exc).__name__} at {file}:{frame.tb_lineno}"


def _assertions(workflow: Any, seen: set[int]) -> bool:
    """Catch missing assertions. Reviewing what the assertions prove remains essential."""
    if isinstance(workflow, partial):
        workflow = workflow.func
    if not inspect.isroutine(workflow):
        workflow = workflow.__call__
    if id(workflow) in seen:
        return False
    seen.add(id(workflow))
    source = dedent(inspect.getsource(workflow))
    nodes = list(ast.walk(ast.parse(source)))
    if any(
        isinstance(node, ast.Assert) and not isinstance(node.test, ast.Constant)
        for node in nodes
    ):
        return True
    # A reusable workflow may delegate to a named assertion helper.
    namespace = inspect.getclosurevars(workflow)
    helpers = {**namespace.globals, **namespace.nonlocals}
    for node in nodes:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            helper = helpers.get(node.func.id)
            if inspect.isfunction(helper) and _assertions(helper, seen):
                return True
    return False


def _exercise(
    dispatch: Dispatch, workflow: Case, make: Make, trace: list[Row]
) -> tuple[str, str]:
    stage = "setup"
    failure = None
    outcome = "incomplete"
    reason = "The fixture did not run the workflow."

    def send(tool: str, arguments: Mapping[str, Any]) -> list[Outcome]:
        results = dispatch.execute(tool, arguments, host=host)
        if not results:
            raise RuntimeError("Dispatch returned no outcomes.")
        trace.append({"tool": tool, "outcomes": [_decision(one) for one in results]})
        return results

    try:
        with make() as (host, fixture):
            if not isinstance(host, Host):
                raise TypeError("The fixture must supply a Host.")
            try:
                workflow(send, fixture)
                if trace and _assertions(workflow, set()):
                    outcome, reason = "passed", ""
                else:
                    outcome, reason = (
                        "failed",
                        "Call send and assert the effect or refusal.",
                    )
            except Exception as exc:
                failure = exc
                outcome = "failed" if isinstance(exc, AssertionError) else "incomplete"
                reason = "Workflow " + _location(exc)
                raise
            finally:
                stage = "teardown"
    except Exception as exc:
        if exc is not failure:
            return "incomplete", f"Fixture {stage} " + _location(exc)
    return outcome, reason


def _run(
    dispatch: Dispatch, key: Key, workflow: Case, make: Make, emit: Emit | None
) -> Row:
    trace: list[Row] = []
    started = perf_counter()
    outcome, reason = _exercise(dispatch, workflow, make, trace)
    duration = perf_counter() - started
    capability, case = key
    record = {"capability": capability, "case": case, "trace": trace}
    reference = _digest(
        json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    )
    row: Row = {
        "capability": capability,
        "case": case,
        "selected": True,
        "outcome": outcome,
        "duration": duration,
        "reason": reason,
        "evidence": reference,
    }
    if emit is not None:
        emit({**row, "trace": trace})
    return row


def _inventory(cases: Mapping[Key, Case]) -> dict[Key, Case]:
    """Check all case IDs before starting the first fixture."""
    selected: dict[Key, Case] = {}
    for key, workflow in cases.items():
        if (
            not isinstance(key, tuple)
            or len(key) != 2
            or not all(
                isinstance(part, str) and part and part.strip() == part for part in key
            )
        ):
            raise ValueError("Use a pair of nonempty capability and case names.")
        if key in selected or not callable(workflow):
            raise ValueError(f"{key!r} Register one callable per scenario.")
        selected[key] = workflow
    if not selected:
        raise ValueError("Provide at least one installed workflow.")
    return selected


def check_scenarios(
    dispatch: Dispatch,
    cases: Mapping[tuple[str, str], Callable[..., None]],
    make: Callable[[], ContextManager[tuple[Host, Any]]],
) -> tuple[Mapping[str, object], ...]:
    """Run each workflow once with a fresh scoped host and isolated fixture.

    Supply a context manager ``make()`` yielding ``(host, fixture)``. A workflow
    receives ``send`` and the fixture. Each send returns ordered outcomes from
    ``dispatch.execute``. Assert both the result and the resulting fixture state,
    including unchanged state after a refusal. In a pytest test::

        def finish(send, tasks):
            result, = send("create", {"path": "todo/finish", "id": "T1"})
            assert result.status == "committed"
            assert tasks["T1"].done

        cases = {("tasks", "finish"): finish}
        rows = check_scenarios(dispatch, cases, make)
        assert all(row["outcome"] == "passed" for row in rows), rows

    A missing call or failed assertion fails its case. Fixture and runner
    errors leave incomplete evidence. No payloads appear in the report.
    """
    if not __debug__:
        raise RuntimeError("Run installed scenarios with assertions enabled.")
    selected = _inventory(cases)
    emit = None
    if observer := _observer.get():
        callback, select = observer
        if select is None or select(dispatch, selected, make):
            emit = callback
    return tuple(
        _run(dispatch, key, work, make, emit) for key, work in selected.items()
    )
