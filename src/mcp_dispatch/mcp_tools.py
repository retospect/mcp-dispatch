"""A registry's tools, as an MCP server shows them."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import CancelledError
from dataclasses import dataclass
from functools import cache
from inspect import isawaitable
from typing import TYPE_CHECKING, Any, Literal, TypedDict, Unpack, cast

from mcp_dispatch import _execution as _ex
from mcp_dispatch import _mcp_exec as _mx
from mcp_dispatch import registry as _reg
from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch._scope import scoped
from mcp_dispatch.errors import DispatchError
from mcp_dispatch.tags import SEARCH, Tool

if TYPE_CHECKING:
    from mcp import types
    from mcp.server.fastmcp import FastMCP

log = logging.getLogger("mcp_dispatch")
type _Params = types.CallToolRequestParams
type _Result = types.CallToolResult
type HostFactory = Callable[[Any], Host | Awaitable[Host]]
type CallNext = Callable[[], Awaitable[_Result]]
type CallWrapper = Callable[[str, Mapping[str, Any], Any, CallNext], Awaitable[_Result]]
type DeadlineHandler = Callable[..., _Result | Outcome | Awaitable[_Result | Outcome]]

_ATOMIC = (
    "every call is checked before any write starts, and a failed write stops"
    " later writes while keeping earlier receipts."
)
_INDEP = "each runs on its own and all are answered together."


class _RegisterKwargs(TypedDict, total=False):
    example_path: str | None
    open_world: bool
    options: MountOptions | None


@dataclass(frozen=True)
class MountOptions:
    """Server, concurrency, deadline and wire-response hooks for mounted tools."""

    example_path: str | None = None
    open_world: bool = False
    tool_meta: Mapping[str, Any] | None = None
    wrap_call: CallWrapper | None = None
    max_concurrent_batches: int | None = None
    deadline_s: float | None = None
    on_deadline: DeadlineHandler | None = None
    write_batch: Literal["atomic", "independent"] = "atomic"
    single_text: bool = False
    direct_call_result: Literal["result", "content"] = "result"

    def __post_init__(self) -> None:
        if self.write_batch not in ("atomic", "independent"):
            raise ValueError(f"invalid write_batch: {self.write_batch!r}")
        if self.direct_call_result not in ("result", "content"):
            raise ValueError(f"invalid direct_call_result: {self.direct_call_result!r}")
        if self.max_concurrent_batches is not None and self.max_concurrent_batches < 1:
            raise ValueError("max_concurrent_batches must be at least 1.")
        d = self.deadline_s
        if d is not None and (not math.isfinite(d) or d <= 0):
            raise ValueError("deadline_s must be a positive finite number.")
        if self.on_deadline is not None and d is None:
            raise ValueError("on_deadline requires deadline_s.")


def tool_annotations(tool: Tool, *, open_world: bool = False) -> types.ToolAnnotations:
    """What a client may use to decide whether to ask the person first."""
    from mcp.types import ToolAnnotations

    if not tool.writes:
        return ToolAnnotations(readOnlyHint=True, openWorldHint=open_world)
    return ToolAnnotations(
        readOnlyHint=False, destructiveHint=tool.destructive, openWorldHint=open_world
    )


def hints(tool: Tool, *, open_world: bool = False) -> dict[str, Any]:
    """A tool's annotations as plain data, for a test to compare."""
    return tool_annotations(tool, open_world=open_world).model_dump(exclude_none=True)


def _calls(what: str, key: str, *, atomic: bool = False) -> dict[str, Any]:
    t = (
        " Every call is checked first; if any fails preflight nothing writes, and a write failure stops later writes."
        if atomic
        else " Each runs on its own; all are answered together."
    )
    d = f"In place of `{key}`, for several {what} at once: a list of up to {_reg.MAX_CALLS} calls, each an object with its own `{key}` and arguments.{t}"
    return {"type": "array", "items": {"type": "object"}, "description": d}


def schema(
    tool: Tool,
    *,
    example_path: str | None = None,
    write_batch: Literal["atomic", "independent"] = "atomic",
) -> dict[str, Any]:
    """Input schema of a tool: ``path``/``calls`` (or ``q``/``t``/``calls``)."""
    if tool.name == SEARCH:
        k = 'Only this kind, e.g. "skill" for the how-to guides. Left out: every kind.'
        props: dict[str, Any] = {
            "q": {"type": "string", "description": "What to look for, in plain words."},
            _reg.KIND_KEY: {"type": "string", "description": k},
            _reg.CALLS_KEY: _calls("searches", "q"),
        }
    else:
        ex = f', e.g. "{example_path}"' if example_path else ""
        p = f'Where the call goes: "<package>/<action>"{ex}. With a `?` at the end it returns help.'
        at = tool.writes and write_batch == "atomic"
        props = {
            _reg.PATH_KEY: {"type": "string", "description": p},
            _reg.CALLS_KEY: _calls("calls", _reg.PATH_KEY, atomic=at),
        }
    return {"type": "object", "properties": props, "additionalProperties": True}


def listed(registry: _reg.Registry) -> list[Tool]:
    """The tools in client order: readers, search, then writers."""
    h = registry.host_tools
    return [
        *(t for t in h if not t.writes),
        *(t for t in registry.tools.values() if t.name == SEARCH),
        *(t for t in h if t.writes),
    ]


def _build_tools(
    reg: _reg.Registry, host: Host, opts: MountOptions
) -> list[types.Tool]:
    from mcp import types

    view = scoped(
        reg,
        cache(lambda t, p: _mx._complete(host.visible(t, p)) is True),
        write_batch=opts.write_batch,
    )
    pkg, sep, act = (opts.example_path or "").partition("/")
    ex: str | None = None
    if sep and pkg in reg.names():
        try:
            ex = opts.example_path if act in view.package(pkg).actions else None
        except DispatchError:
            ex = None
    meta = dict(opts.tool_meta) if opts.tool_meta else None
    out = []
    for t in listed(view):
        f = schema(t, example_path=ex, write_batch=opts.write_batch)
        if t.name == SEARCH and not view.suggest_skills:
            kp = f["properties"][_reg.KIND_KEY]
            kp["description"] = "Restrict the search to one listed kind."
        ind = opts.write_batch == "independent" and t.writes
        d = t.description.replace(_ATOMIC, _INDEP) if ind else t.description
        a = tool_annotations(t, open_world=opts.open_world)
        item = types.Tool(
            name=t.name, description=d, inputSchema=f, annotations=a, _meta=meta
        )
        out.append(item)
    return out


class _Lease:
    def __init__(self, lim: Any) -> None:
        self.lim, self._lock, self._tok = lim, threading.Lock(), cast(Any, None)
        self._n, self._done = 0, False

    async def acquire(self) -> None:
        if self.lim is not None:
            tok = object()
            await self.lim.acquire_on_behalf_of(tok)
            with self._lock:
                self._tok = tok

    def run_worker(self, fn: Any, *args: Any) -> Any:
        from anyio import from_thread

        with self._lock:
            if self._done:
                raise CancelledError()
            self._n += 1
        try:
            return fn(*args)
        finally:
            with self._lock:
                self._n -= 1
                tok = self._tok if self._done and self._n == 0 else None
                if tok is not None:
                    self._tok = None
            if tok is not None:
                try:
                    from_thread.run_sync(self.lim.release_on_behalf_of, tok)
                except RuntimeError:
                    pass

    def close(self) -> None:
        with self._lock:
            self._done = True
            tok = self._tok if self._n == 0 else None
            if tok is not None:
                self._tok = None
        if tok is not None:
            self.lim.release_on_behalf_of(tok)


def _as_host(val: Any) -> Host:
    if isinstance(val, Host):
        return val
    raise TypeError("The request factory must return a Host.")


def _is_async_host(h: Host) -> bool:
    return _mx._is_async(h.run) or _mx._is_async(h.authorize)


def _item_slots(item: Any, is_read: bool) -> int:
    if is_read and isinstance(item, Mapping) and _reg.PATH_KEY not in item:
        ids = item.get("id")
        if isinstance(ids, list) and 1 <= len(ids) <= _reg.MAX_CALLS:
            return len(ids)
    return 1


def _expected_count(reg: _reg.Registry, p: _Params) -> int:
    args = p.arguments
    if not isinstance(args, Mapping):
        return 1
    is_read = p.name == reg.read_tool
    if _reg.CALLS_KEY in args:
        raw = args[_reg.CALLS_KEY]
        if isinstance(raw, str):
            try:
                raw = _reg.parse_batch(dict(args), p.name).calls
            except DispatchError:
                return 1
        if isinstance(raw, list) and 1 <= len(raw) <= _reg.MAX_CALLS:
            return sum(_item_slots(c, is_read) for c in raw)
        return 1
    return _item_slots(args, is_read)


def _has_commit(res: _Result) -> bool:
    items = (res.structuredContent or {}).get("items", [])
    return any(isinstance(i, Mapping) and i.get("status") == "committed" for i in items)


@dataclass(frozen=True)
class _Mounted:
    reg: _reg.Registry
    host: HostFactory
    opts: MountOptions
    lim: Any

    def _sync_work(self, p: _Params, target: Any, pr: _mx._Progress) -> tuple[str, Any]:
        ctx, actor = target
        raw: Any = self.host(ctx) if actor is None else actor
        if isawaitable(raw):
            return "await", raw
        host = _as_host(raw)
        if actor is None and _is_async_host(host):
            return "async", host
        return "done", _mx._run_sync(self.reg, p, host, self.opts.write_batch, pr)

    async def _run_host(
        self, p: _Params, ctx: Any, pr: _mx._Progress, lease: _Lease
    ) -> Any:
        import anyio

        pol, actor = (self.opts.write_batch, True, lease), None
        if _mx._is_async(self.host):
            actor = _as_host(await cast(Awaitable[Any], self.host(ctx)))
            if _is_async_host(actor):
                return await _mx._run_async(self.reg, p, actor, pol, pr)
        rw = lease.run_worker
        kind, val = await anyio.to_thread.run_sync(
            rw, self._sync_work, p, (ctx, actor), pr, abandon_on_cancel=True
        )
        if kind == "done":
            return val
        found = _as_host(await val if kind == "await" else val)
        return await _mx._run_async(self.reg, p, found, pol, pr)

    async def _exec(self, p: _Params, ctx: Any, pr: _mx._Progress) -> _Result:
        from mcp import types

        pr.reset()
        lease = _Lease(self.lim)
        try:
            await lease.acquire()
            res = await self._run_host(p, ctx, pr, lease)
        except BaseException as exc:
            if isinstance(exc, DispatchError):
                res = [_ex._refused(exc)]
            elif isinstance(exc, Exception):
                log.exception("Cannot establish a request host")
                err = DispatchError("Internal", "cannot establish a request host")
                res = [Outcome("failed", err.render(), error=err.code)]
            else:
                pr.cancel.set()
                raise
        finally:
            lease.close()
        if res is None:
            txt = types.TextContent(type="text", text=f"Unknown tool: {p.name}")
            return types.CallToolResult(content=[txt], isError=True)
        return _mx._response(res, single_text=self.opts.single_text)

    async def call(self, params: _Params, ctx: Any) -> _Result:
        import anyio

        lim_s = self.opts.deadline_s
        due = time.monotonic() + lim_s if lim_s is not None else None
        pr = _mx._Progress(
            anyio.get_cancelled_exc_class(),
            deadline_at=due,
            expected_count=_expected_count(self.reg, params),
        )
        saved: list[_Result] = []
        w, args = self.opts.wrap_call, params.arguments or {}

        async def run() -> _Result:
            res = await self._exec(params, ctx, pr)
            if _has_commit(res):
                saved.append(res.model_copy(deep=True))
            return res

        try:
            out: _Result | None = None
            with anyio.move_on_after(lim_s) as sc:
                pr.scope = sc
                out = await (w(params.name, args, ctx, run) if w is not None else run())
            if _mx._task_cancelling():
                raise pr.cancelled_cls()
            late = sc.cancel_called or out is None or (not pr.finished and pr.expired())
            if lim_s is not None and late:
                res = (
                    saved[-1]
                    if saved and pr.finished
                    else await _mx._deadline_reply(params, ctx, pr, self.opts)
                )
            else:
                assert out is not None
                res = out
        except Exception:
            if saved:
                log.exception("wrap_call failed after commit; preserving receipts")
                return saved[-1]
            raise
        await anyio.lowlevel.checkpoint_if_cancelled()
        return res

    async def discover(self, ctx: Any, tools: list[types.Tool]) -> None:
        import anyio
        from mcp import types
        from mcp.shared.exceptions import McpError

        def sync_disc() -> tuple[str, Any]:
            raw: Any = self.host(ctx)
            if isawaitable(raw):
                return "await", raw
            return "done", _build_tools(self.reg, _as_host(raw), self.opts)

        try:
            if _mx._is_async(self.host):
                actor = _as_host(await cast(Awaitable[Any], self.host(ctx)))
            else:
                kind, val = await anyio.to_thread.run_sync(sync_disc)
                if kind == "done":
                    tools.extend(val)
                    return
                actor = _as_host(await val)
            found = await anyio.to_thread.run_sync(
                _build_tools, self.reg, actor, self.opts
            )
            tools.extend(found)
        except Exception as exc:
            if not isinstance(exc, DispatchError):
                log.exception("Cannot establish a discovery host")
            if not tools:
                m = (
                    exc.render()
                    if isinstance(exc, DispatchError)
                    else "Cannot establish a discovery host"
                )
                err = types.ErrorData(code=types.INTERNAL_ERROR, message=m)
                raise McpError(err) from None


def _direct(mcp: FastMCP, registry: _reg.Registry, opts: MountOptions) -> None:
    from mcp import types

    h, native = mcp._mcp_server.request_handlers, mcp.call_tool

    async def list_tools() -> list[types.Tool]:
        res = await h[types.ListToolsRequest](types.ListToolsRequest())
        assert isinstance(res.root, types.ListToolsResult)
        return res.root.tools

    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        if name not in registry.tools:
            return await native(name, arguments)
        p = types.CallToolRequestParams(name=name, arguments=arguments)
        root = (await h[types.CallToolRequest](types.CallToolRequest(params=p))).root
        return (
            getattr(root, "content", root)
            if opts.direct_call_result == "content"
            else root
        )

    setattr(mcp, "list_tools", list_tools)
    setattr(mcp, "call_tool", call_tool)


def register(
    mcp: FastMCP,
    registry: _reg.Registry,
    host: HostFactory,
    **kwargs: Unpack[_RegisterKwargs],
) -> None:
    """Keep request-specific listings out of the SDK's shared tool cache."""
    import anyio
    from mcp import types

    if bad := set(kwargs) - {"example_path", "open_world", "options"}:
        raise TypeError(
            f"register() got unexpected keyword(s): {', '.join(sorted(bad))}"
        )
    if kwargs.get("options") is not None and (
        "example_path" in kwargs or "open_world" in kwargs
    ):
        raise TypeError("pass either options or example_path/open_world, not both")
    opts = cast(MountOptions | None, kwargs.get("options")) or MountOptions(
        example_path=kwargs.get("example_path"),
        open_world=bool(kwargs.get("open_world", False)),
    )
    cap = opts.max_concurrent_batches
    lim = anyio.CapacityLimiter(cap) if cap else None
    mounted = _Mounted(registry, host, opts, lim)
    h = mcp._mcp_server.request_handlers
    prev_list, prev_call = h[types.ListToolsRequest], h[types.CallToolRequest]

    async def discover(req: types.ListToolsRequest | None) -> types.ServerResult:
        orig = await prev_list(req)
        page = orig.root
        if req is None or not isinstance(page, types.ListToolsResult):
            return orig
        tools = [t for t in page.tools if t.name not in registry.tools]
        await mounted.discover(mcp.get_context(), tools)
        return types.ServerResult(page.model_copy(update={"tools": tools}))

    async def call(req: types.CallToolRequest) -> types.ServerResult:
        if req.params.name not in registry.tools:
            return await prev_call(req)
        return types.ServerResult(await mounted.call(req.params, mcp.get_context()))

    h[types.ListToolsRequest], h[types.CallToolRequest] = discover, call
    _direct(mcp, registry, opts)
