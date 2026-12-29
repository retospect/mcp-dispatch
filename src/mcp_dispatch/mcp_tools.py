"""A registry's tools, as an MCP server shows them."""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from concurrent.futures import CancelledError
from contextlib import AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import cache
from inspect import isawaitable, iscoroutinefunction
from typing import TYPE_CHECKING, Any, Literal

from mcp_dispatch import _execution as _ex
from mcp_dispatch import registry as _reg
from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch._render import render
from mcp_dispatch._scope import scoped
from mcp_dispatch.errors import BAD_INPUT, DispatchError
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
type _TimeoutOut = _Result | Outcome | Awaitable[_Result | Outcome]
type DeadlineHandler = Callable[[str, Mapping[str, Any], Any], _TimeoutOut]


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
    tail = (
        " Every call is checked first; if any fails preflight nothing writes, and a"
        " write failure stops later writes."
        if atomic
        else " Each runs on its own; all are answered together."
    )
    desc = (
        f"In place of `{key}`, for several {what} at once: a list of up to"
        f" {_reg.MAX_CALLS} calls, each an object with its own `{key}`"
        f" and arguments.{tail}"
    )
    return {"type": "array", "items": {"type": "object"}, "description": desc}


def schema(
    tool: Tool,
    *,
    example_path: str | None = None,
    write_batch: Literal["atomic", "independent"] = "atomic",
) -> dict[str, Any]:
    """Input schema of a tool: ``path``/``calls`` (or ``q``/``t``/``calls``)."""
    if tool.name == SEARCH:
        kind = (
            'Only this kind, e.g. "skill" for the how-to guides. Left out: every kind.'
        )
        props: dict[str, Any] = {
            "q": {"type": "string", "description": "What to look for, in plain words."},
            _reg.KIND_KEY: {"type": "string", "description": kind},
            _reg.CALLS_KEY: _calls("searches", "q"),
        }
    else:
        ex = f', e.g. "{example_path}"' if example_path else ""
        desc = f'Where the call goes: "<package>/<action>"{ex}. With a `?` at the end it returns help.'
        atomic = tool.writes and write_batch == "atomic"
        props = {
            _reg.PATH_KEY: {"type": "string", "description": desc},
            _reg.CALLS_KEY: _calls("calls", _reg.PATH_KEY, atomic=atomic),
        }
    return {"type": "object", "properties": props, "additionalProperties": True}


def listed(registry: _reg.Registry) -> list[Tool]:
    """The tools in client order: readers, search, then writers."""
    host = registry.host_tools
    return [
        *(t for t in host if not t.writes),
        *(t for t in registry.tools.values() if t.name == SEARCH),
        *(t for t in host if t.writes),
    ]


def _is_async(fn: Any) -> bool:
    return iscoroutinefunction(fn) or iscoroutinefunction(type(fn).__call__)


async def _resolve_host(factory: HostFactory, ctx: Any) -> Host:
    actor: Any = factory(ctx)
    actor = await actor if isawaitable(actor) else actor
    if not isinstance(actor, Host):
        raise TypeError("The request factory must return a Host.")
    return actor


async def _authorize(item: _reg.Bound | Outcome, host: Host) -> _reg.Bound | Outcome:
    if isinstance(item, Outcome):
        return item
    try:
        check: Callable[[_reg.Bound], object] = host.authorize
        for target in (item, *item.others):
            out = check(target)
            if (await out if isawaitable(out) else out) is not None:
                raise TypeError("authorize must return None or raise DispatchError.")
    except DispatchError as exc:
        return _ex._refused(exc)
    except Exception:
        log.exception("Cannot authorize the call")
        return _ex._refused(DispatchError("Unavailable", "cannot authorize this call"))
    return item


def _invoke_sync(run: Any, bound: _reg.Bound, foci: list[str]) -> Any:
    with _reg.get_scope(foci):
        return run(bound)


async def _run_item(
    host: Host, bound: _reg.Bound, foci: list[str], abandon: bool
) -> Outcome:
    import anyio

    write, cancelled = bound.tool.writes, anyio.get_cancelled_exc_class()
    try:
        if _is_async(host.run):
            with _reg.get_scope(foci):
                res: Any = await host.run(bound)  # type: ignore[misc]
        else:
            res = await anyio.to_thread.run_sync(
                _invoke_sync, host.run, bound, foci, abandon_on_cancel=abandon
            )
            if isawaitable(res):
                with _reg.get_scope(foci):
                    res = await res
        ok = ("refused", "failed", "committed" if write else "read")
        if isinstance(res, Outcome) and (
            res.status in ok or (write and res.status == "unknown")
        ):
            return res
    except (cancelled, CancelledError):
        st, retry = ("unknown", "reconcile") if write else ("failed", "none")
        return Outcome(st, error="Cancelled", retry=retry)
    except Exception:
        log.exception("Host did not confirm the operation")
    return _ex._uncertain(write)


async def _run_plan(
    plan: list[_reg.Bound | Outcome], host: Host, opts: MountOptions, is_read: bool
) -> list[Outcome]:
    foci = [
        str(p.params["id"])
        for p in plan
        if is_read and isinstance(p, _reg.Bound) and "id" in p.params
    ]
    atomic = opts.write_batch == "atomic"
    stop = atomic and any(
        isinstance(p, Outcome) and p.status == "refused" for p in plan
    )
    abandon, results = opts.deadline_s is not None, []
    for item in plan:
        if isinstance(item, Outcome):
            res = item
        elif stop and item.tool.writes:
            res = Outcome("unstarted")
        else:
            res = _ex._note(await _run_item(host, item, foci, abandon), item.repairs)
            stop = stop or (atomic and item.tool.writes and res.status != "committed")
        results.append(res)
        if abandon and res.error == "Cancelled":
            break
    return results


def _content(result: Outcome, blocks: list[types.ContentBlock]) -> Outcome:
    from mcp import types

    raw = result.payload
    vals = raw if isinstance(raw, list | tuple) else (raw,)
    if vals and all(isinstance(v, types.ContentBlock) for v in vals):
        parts = []
        for b in vals:
            if isinstance(b, types.TextContent):
                parts.append(b.text)
            else:
                blocks.append(b)
                parts.append(f"[{b.type} attachment {len(blocks)}]")
        result = replace(result, payload="\n".join(parts))
    blocks.extend(result.content)
    return result


def _response(results: list[Outcome], *, single_text: bool = False) -> _Result:
    from mcp import types

    blocks: list[types.ContentBlock] = []
    shown = render([_content(r, blocks) for r in results])
    text = shown.text
    if single_text and len(shown.items) == 1 and shown.items[0]["status"] != "unknown":
        p = shown.items[0]["payload"]
        text = p if isinstance(p, str) and p else text
    content = [types.TextContent(type="text", text=text), *blocks]
    return types.CallToolResult(
        content=content,
        structuredContent={"items": shown.items},
        isError=not shown.success,
    )


def _visible_example(
    view: _reg.Registry, reg: _reg.Registry, path: str | None
) -> str | None:
    pkg, sep, act = (path or "").partition("/")
    if not sep or pkg not in reg.names():
        return None
    try:
        return path if act in view.package(pkg).actions else None
    except DispatchError:
        return None


@dataclass(frozen=True)
class _Mounted:
    reg: _reg.Registry
    host: HostFactory
    opts: MountOptions
    limiter: Any

    async def execute(self, params: _Params, actor: Host) -> list[Outcome] | None:
        args = params.arguments or {}
        if not isinstance(args, Mapping):
            return [_ex._refused(DispatchError(BAD_INPUT, "send one JSON object"))]
        visible = cache(lambda tool, path: actor.visible(tool, path) is True)
        count = 1
        try:
            snap, view = deepcopy(dict(args)), scoped(self.reg, visible)
            if _reg.CALLS_KEY in snap:
                count = len(_reg.parse_batch(snap, params.name).calls)
            batch = view.batch(snap, params.name)
            items = batch.calls if batch else [snap]
            count = len(items)
        except DispatchError as exc:
            return [_ex._refused(exc)] * count if visible(params.name, "") else None
        except Exception:
            log.exception("Cannot prepare the request")
            fail = _ex._refused(
                DispatchError("Unavailable", "cannot prepare this request")
            )
            return [fail] * count if visible(params.name, "") else None
        if not visible(params.name, ""):
            return None
        plan = [
            await _authorize(_ex._prepare(view, params.name, i), actor) for i in items
        ]
        res = await _run_plan(plan, actor, self.opts, params.name == view.read_tool)
        if batch:
            res[0] = _ex._note(res[0], batch.repairs)
        return res

    async def deadline_result(self, params: _Params, ctx: Any) -> _Result:
        from mcp import types

        if self.opts.on_deadline is not None:
            fb: Any = self.opts.on_deadline(params.name, params.arguments or {}, ctx)
            fb = await fb if isawaitable(fb) else fb
            if isinstance(fb, types.CallToolResult):
                return fb
            if isinstance(fb, Outcome):
                return _response([fb], single_text=self.opts.single_text)
            raise TypeError("on_deadline must return a CallToolResult or Outcome.")
        writes = self.reg.tools[params.name].writes
        hint = "reconcile before retrying" if writes else "retry or narrow the request"
        err = DispatchError(
            "DeadlineExceeded",
            f"call exceeded {self.opts.deadline_s:g}s deadline",
            hint=hint,
        )
        st, retry = ("unknown", "reconcile") if writes else ("failed", "replay")
        out = Outcome(st, err.render(), error=err.code, retry=retry)
        return _response([out], single_text=self.opts.single_text)

    async def request(self, params: _Params, ctx: Any) -> _Result:
        from mcp import types

        try:
            res = await self.execute(params, await _resolve_host(self.host, ctx))
        except DispatchError as exc:
            res = [_ex._refused(exc)]
        except Exception:
            log.exception("Cannot establish a request host")
            err = DispatchError("Internal", "cannot establish a request host")
            res = [Outcome("failed", err.render(), error=err.code)]
        if res is None:
            txt = types.TextContent(type="text", text=f"Unknown tool: {params.name}")
            return types.CallToolResult(content=[txt], isError=True)
        return _response(res, single_text=self.opts.single_text)

    async def call(self, params: _Params, ctx: Any) -> _Result:
        import anyio

        async def bounded() -> _Result:
            async with AsyncExitStack() as stack:
                if self.limiter is not None:
                    await stack.enter_async_context(self.limiter)
                if self.opts.deadline_s is None:
                    return await self.request(params, ctx)
                out: _Result | None = None
                with anyio.move_on_after(self.opts.deadline_s) as scope:
                    out = await self.request(params, ctx)
                if scope.cancel_called or out is None:
                    return await self.deadline_result(params, ctx)
                return out

        wrap = self.opts.wrap_call
        if wrap is not None:
            return await wrap(params.name, params.arguments or {}, ctx, bounded)
        return await bounded()

    async def discover(self, ctx: Any) -> list[types.Tool]:
        from mcp import types
        from mcp.shared.exceptions import McpError

        try:
            view = scoped(self.reg, (await _resolve_host(self.host, ctx)).visible)
            ex = _visible_example(view, self.reg, self.opts.example_path)
            opts, out = self.opts, []
            for t in listed(view):
                fields = schema(t, example_path=ex, write_batch=opts.write_batch)
                if t.name == SEARCH and not view.suggest_skills:
                    desc = "Restrict the search to one listed kind."
                    fields["properties"][_reg.KIND_KEY]["description"] = desc
                meta = dict(opts.tool_meta) if opts.tool_meta else None
                ann = tool_annotations(t, open_world=opts.open_world)
                out.append(
                    types.Tool(
                        name=t.name,
                        description=t.description,
                        inputSchema=fields,
                        annotations=ann,
                        _meta=meta,
                    )
                )
            return out
        except DispatchError as exc:
            err = types.ErrorData(code=types.INTERNAL_ERROR, message=exc.render())
            raise McpError(err) from None
        except Exception:
            log.exception("Cannot establish a discovery host")
            err = types.ErrorData(
                code=types.INTERNAL_ERROR, message="Cannot establish a discovery host"
            )
            raise McpError(err) from None


def register(
    mcp: FastMCP,
    registry: _reg.Registry,
    host: HostFactory,
    *,
    options: MountOptions | None = None,
) -> None:
    """Keep request-specific listings out of the SDK's shared tool cache."""
    import anyio
    from mcp import types

    opts = options or MountOptions()
    cap = opts.max_concurrent_batches
    lim = anyio.CapacityLimiter(cap) if cap else None
    mounted = _Mounted(registry, host, opts, lim)
    handlers = mcp._mcp_server.request_handlers
    prev_list = handlers[types.ListToolsRequest]
    prev_call = handlers[types.CallToolRequest]

    async def discover(req: types.ListToolsRequest | None) -> types.ServerResult:
        orig = await prev_list(req)
        page = orig.root
        if req is None or not isinstance(page, types.ListToolsResult):
            return orig
        tools = [t for t in page.tools if t.name not in registry.tools]
        tools.extend(await mounted.discover(mcp.get_context()))
        return types.ServerResult(page.model_copy(update={"tools": tools}))

    async def call(req: types.CallToolRequest) -> types.ServerResult:
        if req.params.name not in registry.tools:
            return await prev_call(req)
        return types.ServerResult(await mounted.call(req.params, mcp.get_context()))

    handlers[types.ListToolsRequest], handlers[types.CallToolRequest] = discover, call
    _direct(mcp, registry, opts)


def _direct(mcp: FastMCP, registry: _reg.Registry, opts: MountOptions) -> None:
    from mcp import types

    native, handlers = mcp.call_tool, mcp._mcp_server.request_handlers

    async def list_tools() -> list[types.Tool]:
        res = await handlers[types.ListToolsRequest](types.ListToolsRequest())
        assert isinstance(res.root, types.ListToolsResult)
        return res.root.tools

    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        if name not in registry.tools:
            return await native(name, arguments)
        req = types.CallToolRequest(
            params=types.CallToolRequestParams(name=name, arguments=arguments)
        )
        root = (await handlers[types.CallToolRequest](req)).root
        if opts.direct_call_result == "content":
            return getattr(root, "content", root)
        return root

    setattr(mcp, "list_tools", list_tools)
    setattr(mcp, "call_tool", call_tool)
