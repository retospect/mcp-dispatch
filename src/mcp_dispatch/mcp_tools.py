"""A registry's tools, as an MCP server shows them.

Each of the host's tools takes one JSON object: ``path`` plus the action's
arguments as flat keys, or ``calls`` with a list of such objects. The schema
therefore declares those two and lets every other key through; the dispatcher
checks the rest against the action's signature. The ``search`` tool declares
``q`` and ``t`` in place of ``path``. The tools differ in what they may
change, so a client's per-tool permission is a per-risk switch.

The descriptions are the host's (``Tool.description``): they are read by an
assistant before it acts.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from concurrent.futures import CancelledError
from dataclasses import replace
from functools import cache
from inspect import isawaitable
from typing import TYPE_CHECKING, Any, cast

from mcp_dispatch._execution import Host, Outcome, execute
from mcp_dispatch._render import render
from mcp_dispatch._scope import scoped
from mcp_dispatch.errors import DispatchError
from mcp_dispatch.registry import (
    CALLS_KEY,
    KIND_KEY,
    MAX_CALLS,
    PATH_KEY,
    Bound,
    Registry,
)
from mcp_dispatch.tags import SEARCH, Tool

if TYPE_CHECKING:
    from mcp import types
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

log = logging.getLogger("mcp_dispatch")


def tool_annotations(tool: Tool, *, open_world: bool = False) -> ToolAnnotations:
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


def _calls(what: str, key: str) -> dict[str, Any]:
    return {
        "type": "array",
        "items": {"type": "object"},
        "description": (
            f"In place of `{key}`, for several {what} at once: a list of up to"
            f" {MAX_CALLS} calls, each an object with its own `{key}` and arguments."
            " Each runs on its own; all are answered together."
        ),
    }


def schema(tool: Tool, *, example_path: str | None = None) -> dict[str, Any]:
    """The input schema of a tool: ``path`` or ``calls`` (the search: ``q``,
    ``t`` or ``calls``), neither required, every other key let through. The
    dispatcher says what is missing."""
    if tool.name == SEARCH:
        properties: dict[str, Any] = {
            "q": {
                "type": "string",
                "description": "What to look for, in plain words.",
            },
            KIND_KEY: {
                "type": "string",
                "description": 'Only this kind, e.g. "skill" for the how-to guides.'
                " Left out: every kind.",
            },
            CALLS_KEY: _calls("searches", "q"),
        }
    else:
        example = f', e.g. "{example_path}"' if example_path else ""
        properties = {
            PATH_KEY: {
                "type": "string",
                "description": f'Where the call goes: "<package>/<action>"{example}.'
                " With a `?` at the end it returns help.",
            },
            CALLS_KEY: _calls("calls", PATH_KEY),
        }
    return {"type": "object", "properties": properties, "additionalProperties": True}


def listed(registry: Registry) -> list[Tool]:
    """The tools in the order a client sees them: the host's that only read,
    the search, then the host's that write."""
    host = registry.host_tools
    return [
        *(t for t in host if not t.writes),
        *(t for t in registry.tools.values() if t.name == SEARCH),
        *(t for t in host if t.writes),
    ]


async def _await(value: Awaitable[Any]) -> Any:
    return await value


def _complete(value: Any) -> Any:
    """Finish an async operation on its owning loop before the next item."""
    if isawaitable(value):
        from anyio import from_thread

        return from_thread.run(_await, value)
    return value


def _worker_host(host: Host, cancelled: type[BaseException]) -> Host:
    from anyio import from_thread

    if not isinstance(host, Host):
        raise TypeError("The request factory must return a Host.")

    @cache
    def visible(tool: str, path: str) -> bool:
        return _complete(host.visible(tool, path)) is True

    def authorize(bound: Bound) -> None:
        check: Callable[[Bound], object] = host.authorize
        if _complete(check(bound)) is not None:
            raise TypeError("authorize must return None or raise DispatchError.")

    def run(bound: Bound) -> Outcome:
        try:
            from_thread.check_cancelled()
            return cast(Outcome, _complete(host.run(bound)))
        except (cancelled, CancelledError):
            if bound.tool.writes:
                return Outcome("unknown", error="Cancelled", retry="reconcile")
            return Outcome("failed", error="Cancelled")

    return Host(visible, authorize, run)


def _content(result: Outcome, blocks: list[types.ContentBlock]) -> Outcome:
    """Keep native attachments in the response and label their position in text."""
    from mcp import types

    value = result.payload
    values = value if isinstance(value, list | tuple) else (value,)
    if not values or not all(isinstance(v, types.ContentBlock) for v in values):
        return result
    parts = []
    for block in values:
        if isinstance(block, types.TextContent):
            parts.append(block.text)
        else:
            blocks.append(block)
            parts.append(f"[{block.type} attachment {len(blocks)}]")
    return replace(result, payload="\n".join(parts))


def _response(results: list[Outcome]) -> types.CallToolResult:
    from mcp import types

    blocks: list[types.ContentBlock] = []
    display = render([_content(result, blocks) for result in results])
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=display.text), *blocks],
        structuredContent={"items": display.items},
        isError=not display.success,
    )


async def _request(
    registry: Registry,
    params: types.CallToolRequestParams,
    factory: Callable[[Any], Host],
    context: Any,
) -> types.CallToolResult:
    import anyio
    from mcp import types

    def work() -> list[Outcome] | None:
        host = _worker_host(_complete(factory(context)), cancelled)
        results = execute(registry, params.name, params.arguments or {}, host=host)
        # Reuse the visibility decision made inside execute after its snapshot.
        return results if host.visible(params.name, "") else None

    cancelled = anyio.get_cancelled_exc_class()
    try:
        results = await anyio.to_thread.run_sync(work)
    except DispatchError as exc:
        results = [Outcome("refused", exc.render(), error=exc.code, retry="fix")]
    except Exception:
        log.exception("Cannot establish a request host")
        error = DispatchError("Internal", "cannot establish a request host")
        results = [Outcome("failed", error.render(), error=error.code)]
    if results is None:
        return types.CallToolResult(
            content=[
                types.TextContent(type="text", text=f"Unknown tool: {params.name}")
            ],
            isError=True,
        )
    return _response(results)


def _discovery(
    registry: Registry, host: Host, example_path: str | None, open_world: bool
) -> list[types.Tool]:
    from mcp import types

    view = scoped(registry, host.visible)
    if example_path and not any(a.path == example_path for a in view.actions()):
        example_path = None

    def inputs(tool: Tool) -> dict[str, Any]:
        fields = schema(tool, example_path=example_path)
        if tool.name == SEARCH and not view.suggest_skills:
            fields["properties"][KIND_KEY]["description"] = (
                "Restrict the search to one listed kind."
            )
        return fields

    return [
        types.Tool(
            name=tool.name,
            description=tool.description,
            inputSchema=inputs(tool),
            annotations=tool_annotations(tool, open_world=open_world),
        )
        for tool in listed(view)
    ]


def register(
    mcp: FastMCP,
    registry: Registry,
    host: Callable[[Any], Host],
    *,
    example_path: str | None = None,
    open_world: bool = False,
) -> None:
    """Keep request-specific listings out of the SDK's shared tool cache."""
    import anyio
    from mcp import types

    handlers = mcp._mcp_server.request_handlers
    previous_list = handlers[types.ListToolsRequest]
    previous_call = handlers[types.CallToolRequest]

    async def discover(request: types.ListToolsRequest | None) -> types.ServerResult:
        original = await previous_list(request)
        page = original.root
        if request is None or not isinstance(page, types.ListToolsResult):
            return original
        tools = [t for t in page.tools if t.name not in registry.tools]
        context = mcp.get_context()
        cancelled = anyio.get_cancelled_exc_class()

        def visible() -> list[types.Tool]:
            actor = _worker_host(_complete(host(context)), cancelled)
            return _discovery(registry, actor, example_path, open_world)

        try:
            tools.extend(await anyio.to_thread.run_sync(visible))
        except Exception:
            log.exception("Cannot establish a discovery host")
        return types.ServerResult(page.model_copy(update={"tools": tools}))

    async def call(request: types.CallToolRequest) -> types.ServerResult:
        if request.params.name not in registry.tools:
            return await previous_call(request)
        result = await _request(registry, request.params, host, mcp.get_context())
        return types.ServerResult(result)

    handlers[types.ListToolsRequest] = discover
    handlers[types.CallToolRequest] = call
    _direct(mcp, registry)


def _direct(mcp: FastMCP, registry: Registry) -> None:
    """Expose the same views to direct SDK callers of a mounted server."""
    from mcp import types

    native = mcp.call_tool
    handlers = mcp._mcp_server.request_handlers

    async def list_tools() -> list[types.Tool]:
        result = await handlers[types.ListToolsRequest](types.ListToolsRequest())
        assert isinstance(result.root, types.ListToolsResult)
        return result.root.tools

    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        if name not in registry.tools:
            return await native(name, arguments)
        params = types.CallToolRequestParams(name=name, arguments=arguments)
        result = await handlers[types.CallToolRequest](
            types.CallToolRequest(params=params)
        )
        return result.root

    setattr(mcp, "list_tools", list_tools)
    setattr(mcp, "call_tool", call_tool)
