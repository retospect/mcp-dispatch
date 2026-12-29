"""A host in a few lines: the tools, the plugins, initial message and server."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import TYPE_CHECKING, Any, Literal, TypedDict, Unpack

from mcp_dispatch._execution import Host, Outcome, execute, local_host
from mcp_dispatch._skill_meaning import available as meaning_available
from mcp_dispatch.mcp_tools import MountOptions
from mcp_dispatch.registry import GROUP, Registry
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import Plugin, Tool

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP


#: characters of the initial message unless the host sets its own limit
INITIAL_LIMIT = 2000

#: a part for the initial message: how an assistant finds the how-to guides
SKILL_SEARCH = (
    "When you do not know how to do something here, find the how-to guide first:"
    ' `search` with {"q": "<the task in your own words>", "t": "skill"}.'
)


class PluginOptions(TypedDict, total=False):
    """Plugin settings accepted by both integrity checks and dispatch."""

    builtin_skills: bool
    doc_limit: int | None


class RegistryOptions(PluginOptions, total=False):
    """Keyword arguments passed through to the host's registry."""

    search: str | None
    skill_search: Literal["meaning", "words"]


def _check_keywords(
    function: str, keys: Sequence[str], accepted: frozenset[str]
) -> None:
    for key in keys:
        if key not in accepted:
            raise TypeError(f"{function}() got an unexpected keyword argument {key!r}")


class Dispatch:
    """One host: its tools, its plugins and what it tells an assistant first."""

    def __init__(
        self,
        tools: Sequence[Tool] | None = None,
        *,
        group: str = GROUP,
        initial_limit: int | None = INITIAL_LIMIT,
        **registry: Unpack[RegistryOptions],
    ) -> None:
        _check_keywords(
            "Dispatch.__init__", tuple(registry), RegistryOptions.__optional_keys__
        )
        if "skill_search" not in registry and not meaning_available():
            registry["skill_search"] = "words"
        self.registry = Registry(tools, **registry)
        self.group = group
        self.initial_limit = initial_limit
        self._initial: list[str] = []

    # ------------------------------------------------------------- the plugins

    def find_plugins(self) -> list[str]:
        """Discover plugins in ``self.group`` lazily and return new names."""
        before = set(self.registry.names())
        self.registry.load_entry_points(self.group)
        return sorted(set(self.registry.names()) - before)

    def add(self, name: str, plugin: type[Plugin]) -> None:
        """Add one plugin class under ``name``."""
        self.registry.register(name, plugin)

    # ----------------------------------------------------- the initial message

    def add_initial_message(self, text: str) -> None:
        """Append a part to the assistant's initial message."""
        text = text.strip()
        if not text:
            raise ValueError("a part of the initial message has no text")
        self._initial.append(text)

    def skill(self, name: str) -> str:
        """The text of one skill, e.g. as a part of the initial message."""
        found = self.registry.skills.get(name.strip().lower())
        if found is None:
            have = ", ".join(sorted(self.registry.skills)) or "none"
            raise ValueError(f"no skill is called {name!r}; installed: {have}")
        return found.text

    def best_skills(self, q: str, limit: int = 2) -> list[Skill]:
        """The skills that fit a task said in plain words, best first."""
        return self.registry.best_skills(q, limit)

    @property
    def initial_message(self) -> str:
        """The parts, joined; refused when it is longer than the limit."""
        text = "\n\n".join(self._initial)
        if self.initial_limit is not None and len(text) > self.initial_limit:
            raise ValueError(
                f"the initial message is {len(text)} characters; the limit is"
                f" {self.initial_limit}. An assistant reads it in every"
                " conversation: move what is not needed at once into a skill, or"
                " raise the limit with Dispatch(initial_limit=...)"
            )
        return text

    def first_read(self) -> dict[str, int]:
        """Character sizes of the initial message and each listed tool."""
        from mcp_dispatch import mcp_tools

        sizes = {"initial message": len("\n\n".join(self._initial))}
        for tool in mcp_tools.listed(self.registry):
            schema = json.dumps(mcp_tools.schema(tool), ensure_ascii=False)
            sizes[tool.name] = len(tool.description) + len(schema)
        return sizes

    def execute(
        self, tool: str, arguments: Mapping[str, Any], *, host: Host
    ) -> list[Outcome]:
        """Prepare a whole request and return one ordered outcome per position."""
        return execute(self.registry, tool, arguments, host=host)

    # -------------------------------------------------------------- the server

    def mount(
        self,
        mcp: FastMCP,
        host: Callable[[Any], Host],
        *,
        example_path: str | None = None,
        open_world: bool = False,
    ) -> None:
        """Mount the tools with a scoped host factory for requests and discovery."""
        opts = MountOptions(example_path=example_path, open_world=open_world)
        self.mount_with(mcp, host, opts)

    def mount_with(
        self,
        mcp: FastMCP,
        host: Callable[[Any], Host | Awaitable[Host]],
        options: MountOptions | None = None,
    ) -> None:
        """Mount the tools with a host factory and :class:`MountOptions` hooks."""
        _need_mcp()
        from mcp_dispatch import mcp_tools

        mcp_tools.register(mcp, self.registry, host, options=options)

    def server(
        self,
        name: str,
        *,
        host: Callable[[Any], Host] | None = None,
        example_path: str | None = None,
        open_world: bool = False,
        **fastmcp: Any,
    ) -> FastMCP:
        """Create a server with a host factory receiving each MCP context."""
        opts = MountOptions(example_path=example_path, open_world=open_world)
        return self.server_with(name, host=host, options=opts, **fastmcp)

    def server_with(
        self,
        name: str,
        *,
        host: Callable[[Any], Host | Awaitable[Host]] | None = None,
        options: MountOptions | None = None,
        **fastmcp: Any,
    ) -> FastMCP:
        """Create a server with a host factory and :class:`MountOptions` hooks."""
        _need_mcp()
        from mcp.server.fastmcp import FastMCP

        mcp = FastMCP(name, instructions=self.initial_message or None, **fastmcp)
        factory = host or (lambda _ctx: local_host(lambda: nullcontext(None)))
        self.mount_with(mcp, factory, options)
        return mcp


def _need_mcp() -> None:
    try:
        import mcp  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            'serving needs the MCP SDK: install "mcp-dispatch[mcp]"'
        ) from exc
