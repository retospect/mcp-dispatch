"""Sync/async request execution, cancellation, deadline progress and responses."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Mapping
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
    done: list[Outcome] = field(default_factory=list)
    plan_writes: list[bool] | None = None
    repairs: tuple[str, ...] = ()
    cancelled_at: int | None = None


def _is_async(fn: Any) -> bool:
    return iscoroutinefunction(fn) or iscoroutinefunction(type(fn).__call__)


def _is_async_host(h: Host) -> bool:
    return _is_async(h.run) or _is_async(h.authorize)


def _as_host(val: Any) -> Host:
    if isinstance(val, Host):
        return val
    raise TypeError("The request factory must return a Host.")


async def _await(val: Awaitable[Any]) -> Any:
    return await val


def _complete(val: Any) -> Any:
    if not isawaitable(val):
        return val
    from anyio import from_thread

    return from_thread.run(_await, val)


def _release_worker(lim: Any, tok: Any) -> None:
    from anyio import from_thread

    try:
        from_thread.run_sync(lim.release_on_behalf_of, tok)
    except RuntimeError:
        pass


def _cancelled(w: bool) -> Outcome:
    st, r = ("unknown", "reconcile") if w else ("failed", "none")
    return Outcome(st, error="Cancelled", retry=r)


def _clean(v: Any) -> Any:
    if isinstance(v, str):
        return v.encode("utf-8", "replace").decode("utf-8")
    if isinstance(v, list):
        return [_clean(x) for x in v]
    if isinstance(v, dict):
        return {_clean(k): _clean(x) for k, x in v.items()}
    return v


def _content(res: Outcome, blocks: list[Any], types: Any) -> Outcome:
    vals = res.payload if isinstance(res.payload, list | tuple) else (res.payload,)
    if vals and all(isinstance(v, types.ContentBlock) for v in vals):
        parts = []
        for b in vals:
            if isinstance(b, types.TextContent):
                parts.append(b.text)
            else:
                blocks.append(b)
                parts.append(f"[{b.type} attachment {len(blocks)}]")
        res = replace(res, payload="\n".join(parts))
    for blk in getattr(res, "content", ()) or ():
        if isinstance(blk, types.ContentBlock):
            blocks.append(blk)
        else:
            log.warning("Skipping invalid outcome content block: %r", type(blk))
    return res


def _response(results: list[Outcome], *, single_text: bool = False) -> _Result:
    from mcp import types

    blocks: list[types.ContentBlock] = []
    shown = render([_content(r, blocks, types) for r in results])
    items, text = _clean(shown.items), _clean(shown.text)
    if single_text and len(items) == 1:
        i = items[0]
        if i["status"] != "unknown" and i["receipt"] is None and i["retry"] == "none":
            p = i["payload"]
            if isinstance(p, str) and p:
                text = p
    out = [types.TextContent(type="text", text=text), *blocks]
    return types.CallToolResult(
        content=out, structuredContent={"items": items}, isError=not shown.success
    )


def _worker_host(host: Host, cancelled: type[BaseException], halt: list[bool]) -> Host:
    from anyio import from_thread

    def auth(b: _reg.Bound) -> None:
        if _complete(cast(Any, host.authorize)(b)) is not None:
            raise TypeError("authorize must return None or raise DispatchError.")

    def run(b: _reg.Bound) -> Outcome:
        try:
            from_thread.check_cancelled()
            return cast(Outcome, _complete(host.run(b)))
        except (cancelled, CancelledError):
            halt[0] = True
            return _cancelled(b.tool.writes)

    return Host(cache(lambda t, p: _complete(host.visible(t, p)) is True), auth, run)


def _prep(
    reg: _reg.Registry, params: _Params, actor: Host, wb: WriteBatch, prog: _Progress
) -> Any:
    args = params.arguments or {}
    if not isinstance(args, Mapping):
        return [_ex._refused(DispatchError(BAD_INPUT, "send one JSON object"))]
    view = scoped(reg, cache(lambda t, p: actor.visible(t, p) is True), write_batch=wb)
    if params.name not in view.tools:
        return None
    count = 1
    try:
        snap = deepcopy(dict(args))
        if _reg.CALLS_KEY in snap:
            count = len(_reg.parse_batch(snap, params.name).calls)
        items, repairs = expand_batch(
            view._route_each, snap, params.name, read_tool=view.read_tool
        )
        count, prog.repairs = len(items), repairs
    except DispatchError as exc:
        return [_ex._refused(exc)] * count
    except Exception:
        log.exception("Cannot prepare the request")
        err = DispatchError("Unavailable", "cannot prepare this request")
        return [_ex._refused(err)] * count
    return view, [_ex._prepare(view, params.name, i) for i in items]


def _setup(plan: list[Any], is_read: bool, atomic: bool, prog: _Progress) -> Any:
    prog.plan_writes = [isinstance(p, _reg.Bound) and p.tool.writes for p in plan]
    foci = [
        str(p.params["id"])
        for p in plan
        if is_read and isinstance(p, _reg.Bound) and p.params.get("id") is not None
    ]
    ref = any(isinstance(p, Outcome) and p.status == "refused" for p in plan)
    return foci, atomic and ref


def _record(pr: _Progress, it: _reg.Bound, res: Outcome, h: bool, at: bool) -> bool:
    if h and pr.cancelled_at is None:
        pr.cancelled_at = len(pr.done)
    pr.done.append(_ex._note(res, it.repairs))
    return at and it.tool.writes and res.status != "committed"


def _finish(pr: _Progress) -> list[Outcome]:
    if pr.repairs and pr.done:
        pr.done[0] = _ex._note(pr.done[0], pr.repairs)
    return list(pr.done)


def _run_sync(reg: Any, p: _Params, h: Host, wb: WriteBatch, pr: _Progress) -> Any:
    halt = [False]
    w = _worker_host(h, pr.cancelled_cls, halt)
    prep = _prep(reg, p, w, wb, pr)
    if not isinstance(prep, tuple):
        return prep
    view, items = prep
    plan, at = [_ex._authorize(i, w) for i in items], wb == "atomic"
    foci, stop = _setup(plan, p.name == view.read_tool, at, pr)
    with _reg.get_scope(foci):
        for it in plan:
            if halt[0] or (stop and isinstance(it, _reg.Bound) and it.tool.writes):
                pr.done.append(Outcome("unstarted"))
            elif isinstance(it, Outcome):
                pr.done.append(it)
            else:
                stop |= _record(pr, it, _ex._run(w, it), halt[0], at)
    return _finish(pr)


async def _async_auth(item: _reg.Bound | Outcome, host: Host) -> _reg.Bound | Outcome:
    if isinstance(item, Outcome):
        return item
    try:
        for t in (item, *item.others):
            out = cast(Any, host.authorize)(t)
            if (await out if isawaitable(out) else out) is not None:
                raise TypeError("authorize must return None or raise DispatchError.")
    except DispatchError as exc:
        return _ex._refused(exc)
    except Exception:
        log.exception("Cannot authorize the call")
        return _ex._refused(DispatchError("Unavailable", "cannot authorize this call"))
    return item


async def _async_item(
    h: Host, it: _reg.Bound, ab: bool, cc: Any
) -> tuple[Outcome, bool]:
    import anyio

    w = it.tool.writes
    try:
        if _is_async(h.run):
            raw: Any = await cast(Awaitable[Any], h.run(it))
        else:
            raw = await anyio.to_thread.run_sync(h.run, it, abandon_on_cancel=ab)
            raw = await raw if isawaitable(raw) else raw
        ok = ("refused", "failed", "committed" if w else "read")
        if isinstance(raw, Outcome) and (
            raw.status in ok or (w and raw.status == "unknown")
        ):
            return raw, False
    except (cc, CancelledError):
        return _cancelled(w), True
    except Exception:
        log.exception("Host did not confirm the operation")
    return _ex._uncertain(w), False


async def _run_async(reg: Any, p: _Params, h: Host, pol: Any, pr: _Progress) -> Any:
    import anyio

    wb, ab = pol
    w = _worker_host(h, pr.cancelled_cls, [False])
    prep = await anyio.to_thread.run_sync(
        _prep, reg, p, w, wb, pr, abandon_on_cancel=ab
    )
    if not isinstance(prep, tuple):
        return prep
    view, items = prep
    plan, at = [await _async_auth(i, h) for i in items], wb == "atomic"
    foci, stop = _setup(plan, p.name == view.read_tool, at, pr)
    halted = False
    with _reg.get_scope(foci):
        for it in plan:
            if halted or (stop and isinstance(it, _reg.Bound) and it.tool.writes):
                pr.done.append(Outcome("unstarted"))
            elif isinstance(it, Outcome):
                pr.done.append(it)
            else:
                res, halted = await _async_item(h, it, ab, pr.cancelled_cls)
                stop |= _record(pr, it, res, halted, at)
    return _finish(pr)


def _deadline_outcomes(pr: _Progress, writes: bool, limit: float) -> list[Outcome]:
    def mk(w: bool) -> Outcome:
        h = "reconcile before retrying" if w else "retry or narrow the request"
        e = DispatchError(
            "DeadlineExceeded", f"call exceeded {limit:g}s deadline", hint=h
        )
        st, r = ("unknown", "reconcile") if w else ("failed", "replay")
        return Outcome(st, e.render(), error=e.code, retry=r)

    if pr.plan_writes is None:
        return [mk(writes)]
    cut = len(pr.done) if pr.cancelled_at is None else pr.cancelled_at
    out = list(pr.done[:cut])
    if len(out) < len(pr.plan_writes):
        out.append(mk(pr.plan_writes[len(out)]))
        out.extend([Outcome("unstarted")] * (len(pr.plan_writes) - len(out)))
    if pr.repairs and out:
        out[0] = _ex._note(out[0], pr.repairs)
    return out


async def _deadline_reply(
    p: _Params, ctx: Any, pr: _Progress, w: bool, opts: Any
) -> Any:
    from mcp import types

    partial, st = _deadline_outcomes(pr, w, opts.deadline_s), opts.single_text
    commit, cb = any(o.status == "committed" for o in partial), opts.on_deadline
    if cb is None:
        return _response(partial, single_text=st)
    try:
        sig, args = inspect.signature(cb).parameters, p.arguments or {}
        if "outcomes" in sig:
            fb, saw = cb(p.name, args, ctx, outcomes=list(partial)), True
        elif len(sig) >= 4 or any(x.kind == x.VAR_POSITIONAL for x in sig.values()):
            fb, saw = cb(p.name, args, ctx, list(partial)), True
        else:
            fb, saw = cb(p.name, args, ctx), False
        fb = await fb if isawaitable(fb) else fb
        if isinstance(fb, types.CallToolResult):
            return fb if saw or not commit else _response(partial, single_text=st)
        if not isinstance(fb, Outcome):
            raise TypeError("on_deadline must return a CallToolResult or Outcome.")
        if pr.plan_writes is not None:
            cut = len(pr.done) if pr.cancelled_at is None else pr.cancelled_at
            if cut < len(partial):
                partial[cut] = fb
            return _response(partial, single_text=st)
        return _response([fb], single_text=st)
    except Exception:
        if commit:
            log.exception("on_deadline failed after commit; preserving receipts")
            return _response(partial, single_text=st)
        raise
