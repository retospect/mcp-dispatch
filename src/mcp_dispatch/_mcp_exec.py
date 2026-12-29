"""Sync/async request execution, cancellation, deadline progress and responses."""

from __future__ import annotations

import asyncio
import inspect
import logging
import threading
import time
from collections.abc import Awaitable, Iterable, Mapping
from concurrent.futures import CancelledError
from copy import deepcopy
from dataclasses import dataclass, field, replace
from functools import cache
from inspect import isawaitable, iscoroutinefunction
from typing import TYPE_CHECKING, Any, Literal, cast

from mcp_dispatch import _execution as _ex
from mcp_dispatch import registry as _reg
from mcp_dispatch._batch import expand_batch
from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch._render import render
from mcp_dispatch._scope import scoped
from mcp_dispatch.errors import BAD_INPUT, DispatchError

if TYPE_CHECKING:
    from mcp import types

log = logging.getLogger("mcp_dispatch")
type _Params = types.CallToolRequestParams
type _Result = types.CallToolResult
type WriteBatch = Literal["atomic", "independent"]


@dataclass
class _Progress:
    cancelled_cls: type[BaseException]
    deadline_at: float | None = None
    expected_count: int = 1
    done: list[Outcome] = field(default_factory=list)
    plan_writes: list[bool] | None = None
    repairs: tuple[str, ...] = ()
    cancelled_at: int | None = None
    started: bool = False
    finished: bool = False
    noted: bool = False
    saw_async: bool = False
    scope: Any = None
    cancel: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def reset(self) -> None:
        with self.lock:
            self.done.clear()
            self.plan_writes, self.repairs, self.cancelled_at = None, (), None
            self.started = self.finished = self.noted = False

    def expired(self) -> bool:
        return self.deadline_at is not None and time.monotonic() >= self.deadline_at

    def append(self, out: Outcome, *, cancelled: bool = False) -> None:
        with self.lock:
            if cancelled and self.cancelled_at is None:
                self.cancelled_at = len(self.done)
            self.done.append(out)

    def snapshot(self, limit: float) -> tuple[tuple[Outcome, ...], int]:
        def mk(w: bool) -> Outcome:
            h = "reconcile before retrying" if w else "retry or narrow the request"
            m = f"call exceeded {limit:g}s deadline"
            e = DispatchError("DeadlineExceeded", m, hint=h)
            st, r = ("unknown", "reconcile") if w else ("failed", "replay")
            return Outcome(st, e.render(), error=e.code, retry=r)

        with self.lock:
            if self.plan_writes is None:
                n = max(1, self.expected_count)
                return tuple([mk(False)] + [Outcome("unstarted")] * (n - 1)), 0
            cut = len(self.done) if self.cancelled_at is None else self.cancelled_at
            out = list(self.done[:cut])
            if len(out) < len(self.plan_writes):
                out.append(mk(self.plan_writes[len(out)] if self.started else False))
                out.extend([Outcome("unstarted")] * (len(self.plan_writes) - len(out)))
            if self.repairs and out and not self.noted:
                out[0] = _ex._note(out[0], self.repairs)
            return tuple(out), cut


def _is_async(fn: Any) -> bool:
    return iscoroutinefunction(fn) or iscoroutinefunction(type(fn).__call__)


async def _await(val: Awaitable[Any]) -> Any:
    return await val


def _complete(val: Any, pr: _Progress | None = None) -> Any:
    if not isawaitable(val):
        return val
    if pr is not None:
        pr.saw_async = True
    from anyio import from_thread

    return from_thread.run(_await, val)


def _cancelled(w: bool) -> Outcome:
    st, r = ("unknown", "reconcile") if w else ("failed", "none")
    return Outcome(st, error="Cancelled", retry=r)


def _task_cancelling() -> bool:
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


def _check_depth(v: Any, limit: int = 128) -> None:
    stack: list[tuple[Any, int]] = [(v, 0)]
    while stack:
        cur, d = stack.pop()
        if d > limit:
            raise ValueError("maximum nesting depth exceeded")
        if isinstance(cur, dict | list):
            vals = cur.values() if isinstance(cur, dict) else cur
            stack.extend((x, d + 1) for x in vals)


def _clean(v: Any) -> Any:
    if isinstance(v, str):
        return v.encode("utf-8", "replace").decode("utf-8")
    if isinstance(v, list):
        return [_clean(x) for x in v]
    return {_clean(k): _clean(x) for k, x in v.items()} if isinstance(v, dict) else v


def _clean_block(blk: Any, types: Any) -> Any | None:
    if not isinstance(blk, types.ContentBlock):
        return None
    if isinstance(blk, types.TextContent):
        blk = blk.model_copy(update={"text": _clean(blk.text)})
    try:
        blk.model_dump_json()
        return blk
    except Exception:
        return None


def _content(res: Outcome, blocks: list[Any], types: Any) -> Outcome:
    vals = res.payload if isinstance(res.payload, list | tuple) else (res.payload,)
    if vals and all(isinstance(v, types.ContentBlock) for v in vals):
        parts = []
        for b in vals:
            if isinstance(b, types.TextContent):
                parts.append(_clean(b.text))
            elif (clean := _clean_block(b, types)) is not None:
                blocks.append(clean)
                parts.append(f"[{clean.type} attachment {len(blocks)}]")
        res = replace(res, payload="\n".join(parts))
    extra = getattr(res, "content", ())
    if (
        extra in (None, ())
        or isinstance(extra, str | bytes)
        or not isinstance(extra, Iterable)
    ):
        return res
    blocks.extend(c for b in extra if (c := _clean_block(b, types)) is not None)
    return res


def _response(results: list[Outcome], *, single_text: bool = False) -> _Result:
    from mcp import types

    def build(xs: list[Outcome]) -> _Result:
        blocks: list[types.ContentBlock] = []
        shown = render([_content(r, blocks, types) for r in xs])
        _check_depth(shown.items)
        items, text = _clean(shown.items), _clean(shown.text)
        if single_text and len(items) == 1:
            i = items[0]
            p, ok = i["payload"], i["receipt"] is None and i["retry"] == "none"
            if ok and i["status"] != "unknown" and isinstance(p, str) and p:
                text = p
        out = [types.TextContent(type="text", text=text), *blocks]
        sc, err = {"items": items}, not shown.success
        reply = types.CallToolResult(content=out, structuredContent=sc, isError=err)
        reply.model_dump_json()
        return reply

    try:
        return build(results)
    except Exception:
        log.exception("Cannot serialize MCP result; returning receipt-safe fallback")
        m, safe = "[payload unavailable as JSON]", []
        for r in results:
            try:
                build([r])
                safe.append(r)
            except Exception:
                safe.append(Outcome(r.status, m, r.error, r.receipt, r.retry))
        return build(safe)


def _worker_host(host: Host, pr: _Progress, halt: list[bool]) -> Host:
    from anyio import from_thread

    def auth(b: _reg.Bound) -> None:
        if _complete(cast(Any, host.authorize)(b)) is not None:
            raise TypeError("authorize must return None or raise DispatchError.")

    def run(b: _reg.Bound) -> Outcome:
        if pr.cancel.is_set() or pr.expired():
            halt[0] = True
            return _cancelled(b.tool.writes)
        try:
            from_thread.check_cancelled()
            pr.started = True
            return cast(Outcome, _complete(host.run(b)))
        except (pr.cancelled_cls, CancelledError):
            halt[0] = True
            return _cancelled(b.tool.writes)

    vis = cache(lambda t, p: _complete(host.visible(t, p), pr) is True)
    return Host(vis, auth, run)


def _prep(reg: Any, p: _Params, h: Host, wb: WriteBatch, pr: _Progress) -> Any:
    args = p.arguments or {}
    if not isinstance(args, Mapping):
        return [_ex._refused(DispatchError(BAD_INPUT, "send one JSON object"))]
    view = scoped(reg, cache(lambda t, p_: h.visible(t, p_) is True), write_batch=wb)
    if p.name not in view.tools:
        return None
    count = 1
    try:
        snap = deepcopy(dict(args))
        if _reg.CALLS_KEY in snap:
            count = len(_reg.parse_batch(snap, p.name).calls)
        items, repairs = expand_batch(
            view._route_each, snap, p.name, read_tool=view.read_tool
        )
        count, pr.repairs = len(items), repairs
        prepared = [_ex._prepare(view, p.name, i) for i in items]
        if pr.saw_async:
            _ = (view.actions(), view.searchers(), view.skills, view.files.names())
            for b in prepared:
                if isinstance(b, _reg.Bound) and isinstance(b.params.get("id"), str):
                    view._file_allowed(b.params["id"])
    except DispatchError as exc:
        return [_ex._refused(exc)] * count
    except Exception:
        log.exception("Cannot prepare the request")
        return [
            _ex._refused(DispatchError("Unavailable", "cannot prepare this request"))
        ] * count
    return view, prepared


def _setup(plan: list[Any], is_read: bool, atomic: bool, pr: _Progress) -> Any:
    with pr.lock:
        pr.plan_writes = [isinstance(p, _reg.Bound) and p.tool.writes for p in plan]
    foci = [
        str(p.params["id"])
        for p in plan
        if is_read and isinstance(p, _reg.Bound) and p.params.get("id") is not None
    ]
    return foci, atomic and any(
        isinstance(p, Outcome) and p.status == "refused" for p in plan
    )


def _finish(pr: _Progress) -> list[Outcome]:
    with pr.lock:
        if pr.repairs and pr.done and not pr.noted:
            pr.done[0] = _ex._note(pr.done[0], pr.repairs)
            pr.noted = True
        pr.finished = pr.cancelled_at is None
        return list(pr.done)


def _sync_cancelled(pr: _Progress) -> bool:
    from anyio import from_thread

    if pr.cancel.is_set() or pr.expired():
        return True
    try:
        from_thread.check_cancelled()
    except (pr.cancelled_cls, CancelledError):
        return True
    return False


def _run_sync(reg: Any, p: _Params, h: Host, wb: WriteBatch, pr: _Progress) -> Any:
    halt = [False]
    pr.saw_async |= _is_async(h.visible)
    w = _worker_host(h, pr, halt)
    prep = _prep(reg, p, w, wb, pr)
    if not isinstance(prep, tuple):
        return prep
    view, items = prep
    plan, at = [_ex._authorize(i, w) for i in items], wb == "atomic"
    foci, stop = _setup(plan, p.name == view.read_tool, at, pr)
    with _reg.get_scope(foci):
        for it in plan:
            halt[0] = halt[0] or _sync_cancelled(pr)
            if halt[0] or (stop and isinstance(it, _reg.Bound) and it.tool.writes):
                pr.append(Outcome("unstarted"), cancelled=halt[0])
            elif isinstance(it, Outcome):
                pr.append(it)
            else:
                res = _ex._note(_ex._run(w, it), it.repairs)
                pr.append(res, cancelled=halt[0])
                stop |= at and it.tool.writes and res.status != "committed"
                halt[0] = halt[0] or _sync_cancelled(pr)
    return _finish(pr)


async def _async_auth(item: Any, host: Host, lease: Any, ab: bool) -> Any:
    from anyio.to_thread import run_sync

    if isinstance(item, Outcome):
        return item
    try:
        auth, rw = cast(Any, host.authorize), lease.run_worker
        for t in (item, *item.others):
            out = (
                await auth(t)
                if _is_async(auth)
                else await run_sync(rw, auth, t, abandon_on_cancel=ab)
            )
            if (await out if isawaitable(out) else out) is not None:
                raise TypeError("authorize must return None or raise DispatchError.")
    except DispatchError as exc:
        return _ex._refused(exc)
    except Exception:
        log.exception("Cannot authorize the call")
        return _ex._refused(DispatchError("Unavailable", "cannot authorize this call"))
    return item


def _external_cancel(pr: _Progress) -> bool:
    return not (pr.scope is not None and pr.scope.cancel_called) and _task_cancelling()


async def _async_item(h: Host, it: _reg.Bound, lease: Any, ab: bool, pr: Any) -> Any:
    from anyio.to_thread import run_sync

    def sync_it(b: _reg.Bound) -> Any:
        if pr.cancel.is_set() or pr.expired():
            raise CancelledError()
        pr.started = True
        return h.run(b)

    w, rw = it.tool.writes, lease.run_worker
    try:
        if _is_async(h.run):
            pr.started = True
            raw: Any = await cast(Awaitable[Any], h.run(it))
        else:
            raw = await run_sync(rw, sync_it, it, abandon_on_cancel=ab)
            raw = await raw if isawaitable(raw) else raw
        ok = ("refused", "failed", "committed" if w else "read")
        if isinstance(raw, Outcome) and (
            raw.status in ok or (w and raw.status == "unknown")
        ):
            return raw, False
    except (pr.cancelled_cls, CancelledError):
        if _external_cancel(pr):
            pr.cancel.set()
            raise
        return _cancelled(w), True
    except Exception:
        log.exception("Host did not confirm the operation")
    return _ex._uncertain(w), False


async def _async_cancelled(pr: _Progress) -> bool:
    import anyio

    if pr.cancel.is_set() or _external_cancel(pr):
        pr.cancel.set()
        raise pr.cancelled_cls()
    try:
        await anyio.lowlevel.checkpoint_if_cancelled()
    except (pr.cancelled_cls, CancelledError):
        if _external_cancel(pr):
            pr.cancel.set()
            raise
        return True
    return pr.expired()


async def _run_async(reg: Any, p: _Params, h: Host, pol: Any, pr: _Progress) -> Any:
    from anyio.to_thread import run_sync

    wb, ab, lease = pol
    pr.saw_async |= _is_async(h.visible)
    w, rw = _worker_host(h, pr, [False]), lease.run_worker
    prep = await run_sync(rw, _prep, reg, p, w, wb, pr, abandon_on_cancel=ab)
    if not isinstance(prep, tuple):
        return prep
    view, items = prep
    plan, at = [await _async_auth(i, h, lease, ab) for i in items], wb == "atomic"
    foci, stop = _setup(plan, p.name == view.read_tool, at, pr)
    halted = False
    with _reg.get_scope(foci):
        for it in plan:
            halted = halted or await _async_cancelled(pr)
            if halted or (stop and isinstance(it, _reg.Bound) and it.tool.writes):
                pr.append(Outcome("unstarted"), cancelled=halted)
            elif isinstance(it, Outcome):
                pr.append(it)
            else:
                res, halted = await _async_item(h, it, lease, ab, pr)
                pr.append(_ex._note(res, it.repairs), cancelled=halted)
                stop |= at and it.tool.writes and res.status != "committed"
                halted = halted or await _async_cancelled(pr)
    return _finish(pr)


def _keeps_receipts(fb: Any, partial: tuple[Outcome, ...]) -> bool:
    try:
        _check_depth(fb.structuredContent)
        fb.model_dump_json()
    except Exception:
        return False
    want = [(i, o.receipt) for i, o in enumerate(partial) if o.status == "committed"]
    if not want:
        return True
    its = (fb.structuredContent or {}).get("items")
    if not isinstance(its, list) or len(its) < len(partial):
        return False
    return all(
        isinstance(its[i], Mapping)
        and (its[i].get("status"), its[i].get("receipt")) == ("committed", r)
        for i, r in want
    )


async def _deadline_reply(p: _Params, ctx: Any, pr: _Progress, opts: Any) -> Any:
    from mcp import types

    partial, cut = pr.snapshot(opts.deadline_s)
    cb, st = opts.on_deadline, opts.single_text
    if cb is None:
        return _response(list(partial), single_text=st)
    try:
        sig, args = inspect.signature(cb).parameters, p.arguments or {}
        P = inspect.Parameter
        pos = (P.POSITIONAL_ONLY, P.POSITIONAL_OR_KEYWORD)
        req = sum(x.default is x.empty and x.kind in pos for x in sig.values())
        var = any(x.kind == P.VAR_POSITIONAL for x in sig.values())
        if "outcomes" in sig and sig["outcomes"].kind != P.POSITIONAL_ONLY:
            fb: Any = cb(p.name, args, ctx, outcomes=list(partial))
        elif req >= 4 or var:
            fb = cb(p.name, args, ctx, list(partial))
        else:
            fb = cb(p.name, args, ctx)
        fb = await fb if isawaitable(fb) else fb
        if isinstance(fb, types.CallToolResult):
            if _keeps_receipts(fb, partial):
                return fb
            return _response(list(partial), single_text=st)
        if not isinstance(fb, Outcome):
            raise TypeError("on_deadline must return a CallToolResult or Outcome.")
        out = list(partial)
        if cut < len(out):
            out[cut] = fb
        return _response(out, single_text=st)
    except Exception:
        log.exception("on_deadline failed; preserving deadline snapshot")
        return _response(list(partial), single_text=st)
