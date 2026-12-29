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
from dataclasses import replace
from functools import partial
from pathlib import Path
from textwrap import dedent
from time import perf_counter
from typing import Any

from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch.dispatch import Dispatch
from mcp_dispatch.registry import Bound

type Key = tuple[str, str]
type Case = Callable[..., None]
type Make = Callable[[], ContextManager[tuple[Host, Any]]]
type Row = dict[str, object]
type Emit = Callable[[Row], None]

type Select = Callable[[Dispatch, Mapping[Key, Case], Make], bool]
type OnCall = Callable[[tuple[Bound, ...], Outcome], None]

_observer: ContextVar[tuple[Emit, Select | None, OnCall | None] | None] = ContextVar(
    "scenario_observer", default=None
)


@contextmanager
def observe(
    emit: Emit, *, select: Select | None = None, on_call: OnCall | None = None
) -> Iterator[None]:
    """Let the test harness retain traces from the test it is already measuring."""
    token = _observer.set((emit, select, on_call))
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


def _is_constant_expr(expr: ast.expr) -> bool:
    """True when an expression is composed solely of literal constants."""
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, ast.UnaryOp):
        return _is_constant_expr(expr.operand)
    if isinstance(expr, ast.BinOp):
        return _is_constant_expr(expr.left) and _is_constant_expr(expr.right)
    if isinstance(expr, ast.BoolOp):
        return all(_is_constant_expr(v) for v in expr.values)
    if isinstance(expr, ast.Compare):
        return _is_constant_expr(expr.left) and all(
            _is_constant_expr(c) for c in expr.comparators
        )
    if isinstance(expr, ast.Tuple | ast.List | ast.Set):
        return all(_is_constant_expr(e) for e in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(
            k is not None and _is_constant_expr(k) and _is_constant_expr(v)
            for k, v in zip(expr.keys, expr.values, strict=True)
        )
    return False


def _is_raises_ctx(node: ast.AST) -> bool:
    if not isinstance(node, ast.With | ast.AsyncWith):
        return False
    for item in node.items:
        call = item.context_expr
        if not isinstance(call, ast.Call):
            continue
        fn = call.func
        if isinstance(fn, ast.Attribute) and fn.attr in (
            "raises",
            "assertRaises",
            "assertRaisesRegex",
        ):
            return True
        if isinstance(fn, ast.Name) and fn.id == "raises":
            return True
    return False


def _is_helper_assertion(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
        return False
    attr = node.func.attr
    if isinstance(node.func.value, ast.Name) and node.func.value.id == "pytest":
        return attr in ("raises", "fail")
    return attr.startswith("assert_") or (
        attr.startswith("assert") and len(attr) > 6 and attr[6].isupper()
    )


def _assertions(workflow: Any, seen: set[int]) -> bool:
    """Catch missing or vacuous assertions. Reviewing proof remains essential."""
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
        (isinstance(node, ast.Assert) and not _is_constant_expr(node.test))
        or _is_raises_ctx(node)
        or _is_helper_assertion(node)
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


def _wrap_one(one: Bound, succeeded: list[Bound]) -> Bound:
    op = one._operation
    if op.beside is not None:
        orig_beside = op.beside

        def tracked_beside(*args: Any, **kwargs: Any) -> str:
            out = orig_beside(*args, **kwargs)
            succeeded.append(one)
            return out

        wrapped_op = replace(op, beside=tracked_beside)
    else:
        orig_fn = op.action.fn

        def tracked_fn(*args: Any, **kwargs: Any) -> Any:
            out = orig_fn(*args, **kwargs)
            succeeded.append(one)
            return out

        wrapped_op = replace(op, action=replace(op.action, fn=tracked_fn))
    clone = object.__new__(Bound)
    for k, v in one.__dict__.items():
        object.__setattr__(clone, k, v)
    object.__setattr__(clone, "_operation", wrapped_op)
    return clone


def _observe_bound(bound: Bound, succeeded: list[Bound]) -> Bound:
    if not bound.others:
        return bound
    first = _wrap_one(bound, succeeded)
    rest = tuple(_wrap_one(other, succeeded) for other in bound.others)
    object.__setattr__(first, "others", rest)
    return first


def _tracked_host(host: Host, on_call: OnCall | None) -> Host:
    if on_call is None:
        return host

    def tracked_run(bound: Bound) -> Outcome:
        succeeded: list[Bound] = []
        observed = _observe_bound(bound, succeeded)
        res = host.run(observed)
        expected = "committed" if bound.tool.writes else "read"
        if isinstance(res, Outcome) and res.status == expected:
            executed = tuple(succeeded) if bound.others else (bound,)
            if executed:
                on_call(executed, res)
        return res

    return Host(host.visible, host.authorize, tracked_run)


def _exercise(
    dispatch: Dispatch,
    workflow: Case,
    make: Make,
    trace: list[Row],
    on_call: OnCall | None = None,
) -> tuple[str, str]:
    stage = "setup"
    failure = None
    outcome = "incomplete"
    reason = "The fixture did not run the workflow."

    def send(tool: str, arguments: Mapping[str, Any]) -> list[Outcome]:
        results = dispatch.execute(tool, arguments, host=active_host)
        if not results:
            raise RuntimeError("Dispatch returned no outcomes.")
        trace.append({"tool": tool, "outcomes": [_decision(one) for one in results]})
        return results

    try:
        with make() as (host, fixture):
            if not isinstance(host, Host):
                raise TypeError("The fixture must supply a Host.")
            active_host = _tracked_host(host, on_call)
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
    dispatch: Dispatch,
    key: Key,
    workflow: Case,
    make: Make,
    emit: tuple[Emit, OnCall | None] | None,
) -> Row:
    trace: list[Row] = []
    started = perf_counter()
    outcome, reason = _exercise(
        dispatch, workflow, make, trace, emit[1] if emit is not None else None
    )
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
        emit[0]({**row, "trace": trace})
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
    emit: tuple[Emit, OnCall | None] | None = None
    if observer := _observer.get():
        callback, select, on_call = observer
        if select is None or select(dispatch, selected, make):
            emit = (callback, on_call)
    return tuple(
        _run(dispatch, key, work, make, emit) for key, work in selected.items()
    )
