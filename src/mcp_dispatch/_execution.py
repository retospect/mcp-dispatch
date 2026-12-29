"""One ordered preparation and execution path for a scoped request."""

from __future__ import annotations

import concurrent.futures
import logging
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass, replace
from inspect import isawaitable, iscoroutine
from typing import Any, Literal
from uuid import uuid4

from mcp_dispatch import registry as _reg
from mcp_dispatch._scope import scoped
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, DispatchError
from mcp_dispatch.registry import Bound, Help, Registry

log = logging.getLogger("mcp_dispatch")


@dataclass(frozen=True)
class Outcome:
    """One position in a request. Only a confirmed write has a receipt."""

    status: str
    payload: object = ""
    error: str | None = None
    receipt: str | None = None
    retry: str = "none"
    content: tuple[Any, ...] = ()

    def __post_init__(self) -> None:
        ok = {
            "committed": ("none",),
            "read": ("none",),
            "unstarted": ("none",),
            "refused": ("none", "fix", "reread"),
            "failed": ("none", "fix", "reread", "replay"),
            "unknown": ("replay", "reconcile"),
        }
        if self.retry not in ok.get(self.status, ()):
            raise ValueError("Invalid status or retry advice for this outcome.")
        for v in (self.error, self.receipt):
            if v is not None and (not isinstance(v, str) or not v.strip()):
                raise ValueError("Use a nonempty error code or receipt identifier.")
        if (self.status == "committed") != (self.receipt is not None):
            raise ValueError("Only a committed write must have a receipt.")
        if self.status in ("committed", "read") and self.error is not None:
            raise ValueError("A successful outcome cannot carry an error.")


@dataclass(frozen=True)
class Host:
    """Policy and transaction callbacks bound to one authenticated request."""

    visible: Callable[[str, str], bool]
    authorize: Callable[[Bound], None]
    run: Callable[[Bound], Outcome]


def _refused(exc: DispatchError) -> Outcome:
    return Outcome("refused", exc.render(), error=exc.code, retry="fix")


def _uncertain(write: bool) -> Outcome:
    if write:
        error = DispatchError(
            "Unknown", "write completion is unknown", hint="reconcile before retrying"
        )
        return Outcome("unknown", error.render(), error=error.code, retry="reconcile")
    error = DispatchError(
        "Internal", "something went wrong on the server", hint="try again later"
    )
    return Outcome("failed", error.render(), error=error.code)


def _run_local(
    make: Callable[[], AbstractContextManager[Any]], bound: Bound, writable: bool
) -> Outcome:
    if not writable and bound.tool.writes:
        return _refused(DispatchError("Forbidden", f"{bound.action.path} is read-only"))
    state = "enter"
    try:
        with make() as call:
            state = "invoke"
            result = bound.invoke(call)
            state = "exit"
    except concurrent.futures.CancelledError:
        raise
    except DispatchError as exc:
        return _refused(exc) if state != "exit" else _uncertain(bound.tool.writes)
    except Exception:
        log.exception("Local call failed during %s", state)
        return _uncertain(state != "enter" and bound.tool.writes)
    if state != "exit":
        return _uncertain(bound.tool.writes)
    if bound.tool.writes:
        return Outcome("committed", result, receipt=f"local-{uuid4().hex}")
    return Outcome("read", result)


def local_host(
    make: Callable[[], AbstractContextManager[Any]],
    *,
    visible: Callable[[str, str], bool] | None = None,
    authorize: Callable[[Bound], None] | None = None,
    writable: bool = True,
) -> Host:
    """Confirm immediate local effects only after the context exits successfully."""
    check_visible = (lambda t, p: True) if visible is None else visible

    def check(bound: Bound) -> Any:
        if not writable and bound.tool.writes:
            raise DispatchError("Forbidden", f"{bound.action.path} is read-only")
        return authorize(bound) if authorize is not None else None

    return Host(check_visible, check, lambda b: _run_local(make, b, writable))


def _prepare(
    registry: Registry, tool: str, item: Mapping[str, Any] | DispatchError
) -> Bound | Outcome:
    if isinstance(item, DispatchError):
        return _refused(item)
    try:
        if tool not in registry.tools:
            raise DispatchError(NOT_FOUND, f"this host has no tool {tool!r}")
        bound = registry.resolve(tool, item)
        if isinstance(bound, Help):
            return Outcome("read", bound.text)
        return bound
    except DispatchError as exc:
        return _refused(exc)
    except Exception:
        log.exception("Cannot prepare the call")
        return _refused(DispatchError("Unavailable", "cannot prepare this call"))


def _authorize(item: Bound | Outcome, host: Host) -> Bound | Outcome:
    if isinstance(item, Outcome):
        return item
    try:
        for target in (item, *item.others):
            check: Callable[[Bound], object] = host.authorize
            decision = check(target)
            if iscoroutine(decision):
                decision.close()
            if decision is not None or isawaitable(decision):
                raise TypeError("authorize must return None or raise DispatchError.")
    except DispatchError as exc:
        return _refused(exc)
    except Exception:
        log.exception("Cannot authorize the call")
        return _refused(DispatchError("Unavailable", "cannot authorize this call"))
    return item


def _run(host: Host, bound: Bound) -> Outcome:
    write = bound.tool.writes
    try:
        result = host.run(bound)
        if iscoroutine(result):
            result.close()
        if isawaitable(result):
            raise TypeError("run must return Outcome synchronously.")
        if isinstance(result, Outcome):
            if result.status in ("refused", "failed", "committed" if write else "read"):
                return result
            if write and result.status == "unknown":
                return result
    except Exception:
        log.exception("Host did not confirm the operation")
    return _uncertain(write)


def _note(outcome: Outcome, repairs: tuple[str, ...]) -> Outcome:
    if repairs and isinstance(outcome.payload, str):
        return replace(outcome, payload=_reg.repaired(repairs, outcome.payload))
    return outcome


def _execute(
    plan: list[Bound | Outcome], host: Host, atomic: bool = True
) -> list[Outcome]:
    stop = atomic and any(
        isinstance(p, Outcome) and p.status == "refused" for p in plan
    )
    results = []
    for item in plan:
        if isinstance(item, Outcome):
            result = item
        elif stop and item.tool.writes:
            result = Outcome("unstarted")
        else:
            result = _note(_run(host, item), item.repairs)
            if atomic and item.tool.writes and result.status != "committed":
                stop = True
        results.append(result)
    return results


def execute(
    registry: Registry,
    tool: str,
    arguments: Mapping[str, Any],
    *,
    host: Host,
    write_batch: Literal["atomic", "independent"] = "atomic",
) -> list[Outcome]:
    """Own the whole input, prepare every position, then perform permitted work."""
    if write_batch not in ("atomic", "independent"):
        raise ValueError(f"invalid write_batch {write_batch!r}")
    if not isinstance(arguments, Mapping):
        return [_refused(DispatchError(BAD_INPUT, "send one JSON object"))]
    count = 1
    try:
        snapshot = deepcopy(dict(arguments))
        if _reg.CALLS_KEY in snapshot:
            count = len(_reg.parse_batch(snapshot, tool).calls)
        view = scoped(registry, host.visible, write_batch=write_batch)
        if tool not in view.tools:
            raise DispatchError(NOT_FOUND, f"this host has no tool {tool!r}")
        from mcp_dispatch._batch import expand_batch

        items, batch_repairs = expand_batch(
            view._route_each, snapshot, tool, read_tool=view.read_tool
        )
        count = len(items)
    except DispatchError as exc:
        return [_refused(exc)] * count
    except Exception:
        log.exception("Cannot prepare the request")
        err = DispatchError("Unavailable", "cannot prepare this request")
        return [_refused(err)] * count
    prepared = [_prepare(view, tool, item) for item in items]
    plan = [_authorize(item, host) for item in prepared]
    foci = [
        str(p.params["id"])
        for p in plan
        if tool == view.read_tool
        and isinstance(p, Bound)
        and p.params.get("id") is not None
    ]
    with _reg.get_scope(foci):
        results = _execute(plan, host, write_batch == "atomic")
    if batch_repairs:
        results[0] = _note(results[0], batch_repairs)
    return results
