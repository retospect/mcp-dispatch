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

from collections.abc import Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from mcp_dispatch.errors import DispatchError
from mcp_dispatch.registry import (
    CALLS_KEY,
    KIND_KEY,
    MAX_CALLS,
    PATH_KEY,
    Bound,
    Help,
    Registry,
    label,
    repaired,
    report,
)
from mcp_dispatch.tags import SEARCH, Tool

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP
    from mcp.types import ToolAnnotations

#: What the host does with one checked call: ``run(ctx, bound)`` answers with
#: its text. The host opens its transaction (``bound.tool.writes`` says of
#: which kind), builds what its actions need about the call and returns
#: ``bound.run(<that>)``, or the text of the error.
Run = Callable[[Any, Bound], Awaitable[str]]


def tool_annotations(tool: Tool, *, open_world: bool = False) -> ToolAnnotations:
    """What a client may use to decide whether to ask the person first."""
    from mcp.types import ToolAnnotations

    if not tool.writes:
        return ToolAnnotations(readOnlyHint=True, openWorldHint=open_world)
    return ToolAnnotations(
        readOnlyHint=False, destructiveHint=tool.destructive, openWorldHint=open_world
    )


def hints(tool: Tool, *, open_world: bool = False) -> dict[str, Any]:
    """A tool's annotations as plain data, for a pinned contract."""
    return tool_annotations(tool, open_world=open_world).model_dump(exclude_none=True)


def schema(tool: Tool, *, example_path: str | None = None) -> dict[str, Any]:
    """The input schema of a tool: ``path`` or ``calls`` (the search: ``q``,
    ``t`` or ``calls``), neither required, every other key let through. The
    dispatcher says what is missing."""
    several = (
        f"for several {{what}} at once: a list of up to {MAX_CALLS} calls, each an"
        " object with its own {keys}. Each runs on its own; all are answered together."
    )
    if tool.name == SEARCH:
        first: dict[str, Any] = {
            "q": {
                "type": "string",
                "description": "What to look for, in plain words.",
            },
            KIND_KEY: {
                "type": "string",
                "description": 'Only this kind, e.g. "skill" for the how-to guides.'
                " Left out: every kind.",
            },
        }
        calls = "In place of `q`, " + several.format(
            what="searches", keys="`q` and arguments"
        )
    else:
        example = f', e.g. "{example_path}"' if example_path else ""
        first = {
            PATH_KEY: {
                "type": "string",
                "description": f'Where the call goes: "<package>/<action>"{example}.'
                " With a `?` at the end it returns help.",
            }
        }
        calls = "In place of `path`, " + several.format(
            what="calls", keys="`path` and arguments"
        )
    return {
        "type": "object",
        "properties": {
            **first,
            CALLS_KEY: {
                "type": "array",
                "items": {"type": "object"},
                "description": calls,
            },
        },
        "additionalProperties": True,
    }


def _shape(path: str) -> str:  # only its metadata is used: text in, text out
    return path


def listed(registry: Registry) -> list[Tool]:
    """The tools in the order a client sees them: the host's that only read,
    the search, then the host's that write."""
    host = registry.host_tools
    return [
        *(t for t in host if not t.writes),
        registry.tools[SEARCH],
        *(t for t in host if t.writes),
    ]


def register(
    mcp: FastMCP,
    registry: Registry,
    run: Run,
    *,
    example_path: str | None = None,
    open_world: bool = False,
) -> None:
    """Add the registry's tools to ``mcp``. ``run`` makes each checked call
    (see :data:`Run`). ``example_path`` is a path to name in the schema of
    ``path``; ``open_world`` says whether the tools reach beyond the host."""
    from mcp.server.fastmcp.tools.base import Tool as McpTool
    from mcp.server.fastmcp.utilities.func_metadata import func_metadata

    class PathTool(McpTool):
        """A tool whose arguments are not a fixed signature: the whole object
        goes to the dispatcher."""

        async def run(
            self,
            arguments: dict[str, Any],
            context: Any = None,
            convert_result: bool = False,
        ) -> Any:
            result = await self.fn(arguments, context)
            return self.fn_metadata.convert_result(result) if convert_result else result

    for tool in listed(registry):
        mcp._tool_manager._tools[tool.name] = PathTool(
            fn=_caller(registry, run, tool.name),
            name=tool.name,
            title=None,
            description=tool.description,
            parameters=schema(tool, example_path=example_path),
            fn_metadata=func_metadata(_shape, structured_output=False),
            is_async=True,
            context_kwarg=None,
            annotations=tool_annotations(tool, open_world=open_world),
        )


def _caller(
    registry: Registry, run: Run, tool: str
) -> Callable[[Mapping[str, Any], Any], Awaitable[str]]:
    async def call(arguments: Mapping[str, Any], ctx: Any) -> str:
        try:
            batch = registry.batch(arguments, tool)
        except DispatchError as exc:
            return exc.render()
        if batch is None:
            return await one(arguments, ctx)
        # one after the other, each as if it had come alone
        answers = [(label(item, tool), await one(item, ctx)) for item in batch.calls]
        return repaired(batch.repairs, report(answers))

    async def one(arguments: Mapping[str, Any], ctx: Any) -> str:
        try:
            found = registry.resolve(tool, arguments)
        except DispatchError as exc:
            return exc.render()
        if isinstance(found, Help):
            return found.text
        try:
            answer = await run(ctx, found)
        except DispatchError as exc:
            # a refusal the host's `run` let through, e.g. so that its
            # transaction rolls back: it reads like every other
            answer = exc.render()
        return repaired(found.repairs, answer)

    return call
