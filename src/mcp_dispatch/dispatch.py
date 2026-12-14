"""A host in a few lines: the tools, the plugins, what an assistant is told
first, and the server.

    from mcp_dispatch import SKILL_SEARCH, Dispatch

    dispatch = Dispatch()                  # the standard tools and the search
    dispatch.find_plugins()                # every plugin that is installed
    dispatch.add_initial_message("You keep the lab's notes for its people.")
    dispatch.add_initial_message(SKILL_SEARCH)
    dispatch.server("lab-notes").run()

What an assistant reads before its first call is the initial message, the
tools' descriptions and their schemas, in every conversation. It is kept
small: the initial message has a limit, and what is not needed at once goes
into a skill, which is found through the search when it is needed.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, TypedDict, Unpack

from mcp_dispatch._execution import Host, Outcome, execute
from mcp_dispatch.errors import DispatchError
from mcp_dispatch.registry import GROUP, Bound, Registry
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import Plugin, Tool

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP

    from mcp_dispatch.mcp_tools import Run

log = logging.getLogger("mcp_dispatch")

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
    """One host: its tools, its plugins and what it tells an assistant first.

    ``tools`` is the list of :class:`Tool` an action can be tagged with, in
    the order a client sees them; left out, the standard set. ``search``
    replaces what a client is told about the search tool. ``group`` is the
    entry point group :meth:`find_plugins` looks in. ``initial_limit`` is how
    many characters the initial message may have; ``None`` for no limit.
    Set ``skill_search="words"`` to match guides by shared words without loading the model.
    ``builtin_skills=False`` leaves out the library's own guide package, so a
    plugin of yours can be called ``skill``. ``doc_limit`` is how many
    characters the check lets an action's docstring have; left out,
    ``check.MAX_DOC``.
    """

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
        self.registry = Registry(tools, **registry)
        self.group = group
        self.initial_limit = initial_limit
        self._initial: list[str] = []

    # ------------------------------------------------------------- the plugins

    def find_plugins(self) -> list[str]:
        """Take note of every plugin installed under the entry point group
        and return their names. None is loaded yet: a package is loaded when
        it is first used, and one that cannot be loaded then answers
        ``Unavailable`` (``mcp-dispatch check`` finds it when the host is
        deployed)."""
        before = set(self.registry.names())
        self.registry.load_entry_points(self.group)
        return sorted(set(self.registry.names()) - before)

    def add(self, name: str, plugin: type[Plugin]) -> None:
        """Add one plugin class by hand, under ``name``, the first part of
        its paths."""
        self.registry.register(name, plugin)

    # ----------------------------------------------------- the initial message

    def add_initial_message(self, text: str) -> None:
        """Add a part to what an assistant is told when it connects. The
        parts are joined in the order they were added."""
        text = text.strip()
        if not text:
            raise ValueError("a part of the initial message has no text")
        self._initial.append(text)

    def skill(self, name: str) -> str:
        """The text of one skill, e.g. as a part of the initial message."""
        found = self.registry.skills.get(name.strip().lower())
        if found is None:
            raise ValueError(
                f"no skill is called {name!r}; installed: "
                + (", ".join(sorted(self.registry.skills)) or "none")
            )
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
        """How many characters an assistant reads before its first call: the
        initial message, then each tool's description and schema."""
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
        run: Run,
        *,
        example_path: str | None = None,
        open_world: bool = False,
    ) -> None:
        """Add the tools to a server the host built itself. ``run(ctx, bound)``
        makes one checked call and answers with its text: the host opens its
        transaction (``bound.tool.writes`` says of which kind), builds what
        its actions get as ``call`` and returns ``bound.run(call)``."""
        _need_mcp()
        from mcp_dispatch import mcp_tools

        mcp_tools.register(
            mcp, self.registry, run, example_path=example_path, open_world=open_world
        )

    def server(
        self,
        name: str,
        *,
        call: Callable[[Any], Any] | None = None,
        example_path: str | None = None,
        open_world: bool = False,
        **fastmcp: Any,
    ) -> FastMCP:
        """A server with the tools and the initial message, ready to run:
        ``dispatch.server("notes").run()``.

        ``call(ctx)`` makes what every action gets as its first argument from
        the MCP context of the call; left out, actions get ``None``. Each call
        runs in a worker thread. An action's ``DispatchError`` is answered as
        ``[error:Code] ...``; any other exception is logged and answered as
        ``[error:Internal]`` without its details.
        """
        _need_mcp()
        import anyio.to_thread
        from mcp.server.fastmcp import FastMCP

        async def run(ctx: Any, bound: Bound) -> str:
            def work() -> str:
                try:
                    return bound.run(call(ctx) if call is not None else None)
                except DispatchError as exc:
                    return exc.render()
                except Exception:
                    log.exception("%s failed", bound.action.path)
                    return DispatchError(
                        "Internal",
                        "something went wrong on the server",
                        hint="try again later",
                    ).render()

            return await anyio.to_thread.run_sync(work)

        mcp = FastMCP(name, instructions=self.initial_message or None, **fastmcp)
        self.mount(mcp, run, example_path=example_path, open_world=open_world)
        return mcp


def _need_mcp() -> None:
    """Serving needs the MCP SDK, which a plugin does not: it is an extra."""
    try:
        import mcp  # noqa: F401
    except ImportError as exc:
        raise ImportError(
            'serving needs the MCP SDK: install "mcp-dispatch[mcp]"'
        ) from exc
