"""The tools over MCP, as a client lists and calls them: a real server and the
in-memory client of the SDK."""

from __future__ import annotations

import json
import threading
from contextlib import nullcontext
from typing import Any

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.server.fastmcp import Context, FastMCP
from mcp.shared.memory import (
    create_client_server_memory_streams,
    create_connected_server_and_client_session,
)
from mcp.types import CallToolResult, InitializeResult
from mcp.types import Tool as ListedTool

from mcp_dispatch import (
    CREATE,
    DESTROY,
    GET,
    SKILL_SEARCH,
    Bound,
    Dispatch,
    DispatchError,
    Host,
    MountOptions,
    Outcome,
    Plugin,
    Tool,
    action,
    local_host,
    mcp_tools,
    render,
    searches,
)
from mcp_dispatch.tags import SEARCH_DESCRIPTION, STANDARD_DESCRIPTIONS

CALLS: list[tuple[str, Any]] = []
SEVERAL = (
    "for several {what} at once: a list of up to 20 calls, each an object with its"
    " own {keys}. Each runs on its own; all are answered together."
)
SEVERAL_WRITES = (
    "for several {what} at once: a list of up to 20 calls, each an object with its"
    " own {keys}. Every call is checked first; if any fails preflight nothing writes,"
    " and a write failure stops later writes."
)


class Shelf(Plugin):
    """Books on a shelf."""

    @action(GET)
    def show(self, call: Any, *, book: str) -> str:
        """Show a book.

        Args:
            book: The book's id, e.g. "b1".
        """
        CALLS.append(("show", call))
        if book == "b99":
            raise DispatchError(
                "NotFound",
                "no book has the id 'b99'",
                hint='get {"path": "shelf/list"} lists the books',
            )
        if book == "b13":
            raise RuntimeError("the shelf fell over: /var/lib/books.db is locked")
        return f"{book}: Dune"

    @action(CREATE)
    def add(self, call: Any, *, title: str, tags: list[str] | None = None) -> str:
        """Put a book on the shelf.

        Args:
            title: The book's title, e.g. "Dune".
            tags: What it is about, e.g. ["sf"].
        """
        CALLS.append(("add", call))
        return f"added {title}" + (f" [{', '.join(tags)}]" if tags else "")

    @action(DESTROY)
    def remove(self, call: Any, *, book: str) -> str:
        """Take a book off the shelf for good.

        Args:
            book: The book's id, e.g. "b1".
        """
        CALLS.append(("remove", call))
        return f"{book} is gone"

    @searches(kinds=["book"])
    def find(self, call: Any, *, q: str) -> str:
        """Find books by a word.

        Args:
            q: A word of the title, e.g. "dune".
        """
        CALLS.append(("find", call))
        return f"books for {q}"


class Films(Plugin):
    """Films, to be searched only."""

    @searches()
    def find(self, call: Any, *, q: str) -> str:
        """Find films by a word.

        Args:
            q: A word of the title, e.g. "dune".
        """
        return f"films for {q}"


@pytest.fixture
def dispatch() -> Dispatch:
    CALLS.clear()
    found = Dispatch()
    found.add("shelf", Shelf)
    return found


def results(server: FastMCP, *sent: tuple[str, dict[str, Any]]) -> list[CallToolResult]:
    """What a client gets back for these calls, made one after the other."""

    async def session() -> list[CallToolResult]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return [await client.call_tool(tool, arguments) for tool, arguments in sent]

    return anyio.run(session)


def call(server: FastMCP, tool: str, **arguments: Any) -> str:
    """The text a client gets for one call."""
    (result,) = results(server, (tool, arguments))
    assert result.structuredContent
    items = result.structuredContent["items"]
    assert result.isError == any(
        i["status"] not in ("read", "committed") for i in items
    )
    (content,) = result.content
    assert content.type == "text"
    if len(items) == 1:
        payload = items[0]["payload"]
        assert isinstance(payload, str) and payload in content.text
        return payload
    return content.text


def context_factory(make: Any) -> Any:
    return lambda ctx: local_host(lambda: nullcontext(make(ctx)))


def async_factory(run: Any) -> Any:
    return lambda ctx: Host(
        lambda tool, path: True, lambda bound: None, lambda bound: run(ctx, bound)
    )


def listed(server: FastMCP) -> list[ListedTool]:
    async def session() -> list[ListedTool]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            return (await client.list_tools()).tools

    return anyio.run(session)


def connect(server: FastMCP) -> InitializeResult:
    """What a client is told when it connects."""

    async def session() -> InitializeResult:
        low = server._mcp_server
        async with (
            create_client_server_memory_streams() as (client_side, server_side),
            anyio.create_task_group() as group,
        ):
            group.start_soon(
                lambda: low.run(*server_side, low.create_initialization_options())
            )
            async with ClientSession(*client_side) as client:
                told = await client.initialize()
            group.cancel_scope.cancel()
        return told

    return anyio.run(session)


# --- what a client is told before its first call ---------------------------------


def test_a_client_is_told_the_initial_message_when_it_connects(dispatch):
    dispatch.add_initial_message("You keep the lab's bookshelf.")
    dispatch.add_initial_message(SKILL_SEARCH)
    told = connect(dispatch.server("bookshelf"))
    assert told.serverInfo.name == "bookshelf"
    assert told.instructions == f"You keep the lab's bookshelf.\n\n{SKILL_SEARCH}"
    assert told.capabilities.tools is not None


def test_a_host_with_nothing_to_say_sends_no_instructions(dispatch):
    assert connect(dispatch.server("bookshelf")).instructions is None


def test_a_server_is_not_built_with_an_initial_message_over_the_limit(dispatch):
    dispatch.add_initial_message("x" * 2001)
    with pytest.raises(ValueError, match="is 2001 characters; the limit is 2000"):
        dispatch.server("bookshelf")


def test_the_tools_are_listed_readers_first_then_the_search_then_the_writers(
    dispatch,
):
    tools = listed(dispatch.server("bookshelf"))
    assert [tool.name for tool in tools] == [
        "get",
        "search",
        "create",
        "destroy",
        "share",
    ]
    assert {tool.name: tool.description for tool in tools} == {
        **STANDARD_DESCRIPTIONS,
        "search": SEARCH_DESCRIPTION,
    }
    assert all(tool.title is None and tool.outputSchema is None for tool in tools)


def test_each_tool_says_what_it_may_change(dispatch):
    def hints(server: FastMCP) -> dict[str, dict[str, bool]]:
        return {
            tool.name: tool.annotations.model_dump(exclude_none=True)
            for tool in listed(server)
        }

    assert hints(dispatch.server("bookshelf")) == {
        "get": {"readOnlyHint": True, "openWorldHint": False},
        "search": {"readOnlyHint": True, "openWorldHint": False},
        "create": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "openWorldHint": False,
        },
        "destroy": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "openWorldHint": False,
        },
        "share": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "openWorldHint": False,
        },
    }
    abroad = hints(dispatch.server("bookshelf", open_world=True))
    assert [told["openWorldHint"] for told in abroad.values()] == [True] * 5
    assert abroad["get"] == {"readOnlyHint": True, "openWorldHint": True}
    # the same as plain data, for a host that pins it
    for tool in dispatch.registry.tools.values():
        assert mcp_tools.hints(tool) == hints(dispatch.server("bookshelf"))[tool.name]
        assert mcp_tools.hints(tool, open_world=True) == abroad[tool.name]


def test_a_tool_takes_a_path_or_calls_and_lets_every_other_key_through(dispatch):
    """Read tools describe independent batches and write tools describe atomic batches."""
    schemas = {tool.name: tool.inputSchema for tool in listed(dispatch.server("b"))}
    for name in ("get", "create", "destroy", "share"):
        template = SEVERAL if name == "get" else SEVERAL_WRITES
        assert schemas[name] == {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": 'Where the call goes: "<package>/<action>". With'
                    " a `?` at the end it returns help.",
                },
                "calls": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "In place of `path`, "
                    + template.format(what="calls", keys="`path` and arguments"),
                },
            },
            "additionalProperties": True,
        }
        assert list(schemas[name]["properties"]) == ["path", "calls"]
        assert schemas[name] == mcp_tools.schema(dispatch.registry.tools[name])


def test_the_search_tool_takes_q_and_t_in_place_of_a_path(dispatch):
    (schema,) = (
        tool.inputSchema
        for tool in listed(dispatch.server("bookshelf", example_path="shelf/show"))
        if tool.name == "search"
    )
    assert schema == {
        "type": "object",
        "properties": {
            "q": {"type": "string", "description": "What to look for, in plain words."},
            "t": {
                "type": "string",
                "description": 'Only this kind, e.g. "skill" for the how-to guides.'
                " Left out: every kind.",
            },
            "calls": {
                "type": "array",
                "items": {"type": "object"},
                "description": "In place of `q`, "
                + SEVERAL.format(what="searches", keys="`q` and arguments"),
            },
        },
        "additionalProperties": True,
    }
    assert list(schema["properties"]) == ["q", "t", "calls"]


def test_a_path_the_host_gives_as_an_example_is_named_in_the_schema(dispatch):
    for tool in listed(dispatch.server("bookshelf", example_path="shelf/show")):
        if tool.name != "search":
            assert tool.inputSchema["properties"]["path"]["description"] == (
                'Where the call goes: "<package>/<action>", e.g. "shelf/show". With'
                " a `?` at the end it returns help."
            )
        assert "required" not in tool.inputSchema
        assert tool.inputSchema["additionalProperties"] is True
        assert json.dumps(tool.inputSchema).count("shelf/show") == (
            tool.name != "search"
        )


def test_what_a_server_is_built_with_goes_to_fastmcp(dispatch):
    server = dispatch.server("bookshelf", port=9123, log_level="ERROR")
    assert isinstance(server, FastMCP) and server.name == "bookshelf"
    assert (server.settings.port, server.settings.log_level) == (9123, "ERROR")


# --- calls ----------------------------------------------------------------------


def test_a_call_names_a_path_and_gets_the_text_of_its_action(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", path="shelf/show", book="b1") == "b1: Dune"
    assert call(server, "create", path="shelf/add", title="Emma") == "added Emma"
    assert call(server, "destroy", path=" shelf/remove ", book="b1") == "b1 is gone"
    assert [name for name, _ in CALLS] == ["show", "add", "remove"]


def test_a_search_takes_no_path_and_asks_every_package_or_the_one_of_a_kind(dispatch):
    dispatch.add("films", Films)
    server = dispatch.server("bookshelf")
    assert call(server, "search", q="dune") == (
        "[films]\nfilms for dune\n\n[shelf]\nbooks for dune"
    )
    assert call(server, "search", q="dune", t="book") == "books for dune"
    assert call(server, "search", q="dune", t="film") == "films for dune"
    assert call(server, "search", q="dune", n=3) == (
        "[error:BadInput] search: unknown argument `n`\n"
        'next: search(q); the path "search?" explains them'
    )


def test_the_search_for_the_how_to_guides_is_answered_where_none_is_installed(
    dispatch,
):
    # the search an initial message names, on a host whose plugins ship no skill
    """Each form of the search returns one decision per item."""
    dispatch.add_initial_message(SKILL_SEARCH)
    server = dispatch.server("bookshelf")
    none = "No skills are installed here."
    assert call(server, "search", q="lend a book", t="skill") == none
    # also where a package takes any kind, and as one of several searches
    dispatch.add("films", Films)
    server = dispatch.server("bookshelf")
    assert call(server, "search", q="lend a book", t="skill") == none
    assert call(server, "search", calls=[{"q": "lend a book", "t": "skill"}]) == (none)
    # without `t` the skills take no part where there is none
    assert call(server, "search", q="dune") == (
        "[films]\nfilms for dune\n\n[shelf]\nbooks for dune"
    )


def test_a_path_on_the_search_tool_is_refused_unless_it_asks_for_help(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "search", path="search", q="dune", t="book") == (
        "[error:BadInput] the `search` tool takes no path\n"
        'next: nothing was done; send search {"q": "dune", "t": "book"}'
    )
    assert call(server, "search", path="shelf") == (
        "[error:BadInput] the `search` tool takes no path\n"
        'next: nothing was done; send search {"q": "<words>"}'
    )
    assert call(server, "search", path="shelf/?") == dispatch.registry.help("shelf")
    assert CALLS == []


def test_help_for_everything_says_so_where_no_package_is_installed():
    server = Dispatch().server("bare")
    told = call(server, "get", path="?")
    assert told.splitlines()[:2] == ["No package is installed here.", ""]
    # and a package that is not there is refused without a hint that names none
    assert call(server, "get", path="shelf/show", book="b1") == (
        "[error:NotFound] no package 'shelf' is installed here"
    )


def test_a_path_that_ends_in_a_question_mark_is_answered_with_help_on_any_tool(
    dispatch,
):
    server = dispatch.server("bookshelf")
    registry = dispatch.registry
    root = call(server, "get", path="?")
    assert root == registry.help("")
    assert root.startswith("Packages installed here:\n- shelf: Books on a shelf.\n")
    assert call(server, "destroy", path="shelf/?") == registry.help("shelf")
    assert call(server, "share", path="shelf/add?", title=5) == (
        "shelf/add (tool: create): Put a book on the shelf.\n"
        "Arguments:\n"
        '- title (string; required): The book\'s title, e.g. "Dune".\n'
        '- tags (list of string; default null): What it is about, e.g. ["sf"].'
    )
    assert call(server, "search", path="search?") == registry.help("search")
    assert call(server, "get", path="shelf/add/tags?") == (
        'shelf/add/tags (list of string; default null): What it is about, e.g. ["sf"].'
    )
    assert CALLS == []


def test_several_calls_in_one_are_answered_in_their_original_positions(dispatch):
    """Independent reads continue after a refusal."""
    server = dispatch.server("bookshelf", host=context_factory(lambda ctx: "mira"))
    answer = call(
        server,
        "get",
        calls=[
            {"path": "shelf/show", "book": "b1"},
            {"path": "shelf/show", "book": "b99"},
            {"path": "shelf/add", "title": "Emma"},
            {"path": "shelf/show/book?"},
            {"book": "b2"},
            {"path": "shelf/show", "book": "b2"},
        ],
    )
    assert answer == (
        "[1] read retry=none\nb1: Dune\n\n"
        "[2] refused error=\"NotFound\" retry=fix\n[error:NotFound] no book has the id 'b99'\n"
        'next: get {"path": "shelf/list"} lists the books\n\n'
        '[3] refused error="BadInput" retry=fix\n[error:BadInput] shelf/add goes through the `create` tool,'
        " not `get`\nnext: nothing was done; send the same call with `create`\n\n"
        "[4] read retry=none\nshelf/show/book (string; required): The book's id,"
        ' e.g. "b1".\n\n'
        '[5] refused error="BadInput" retry=fix\n[error:BadInput] a call needs a "path":'
        ' "<package>/<action>"\nnext: the path "?" lists what is installed\n\n'
        "[6] read retry=none\nb2: Dune"
    )
    # each one that was run got its own call context, in the order sent
    assert CALLS == [("show", "mira")] * 3


def test_a_list_of_one_call_is_answered_as_one_call(dispatch):
    """A batch of one keeps the same payload as a single request."""
    server = dispatch.server("bookshelf")
    assert call(server, "get", calls=[{"path": "shelf/show", "book": "b1"}]) == (
        "b1: Dune"
    )
    assert call(server, "search", calls=[{"q": "dune"}]) == ("books for dune")


def test_several_searches_in_one_are_answered_together_as_searches(dispatch):
    """A refused search cannot erase the successful ones."""
    answer = call(
        dispatch.server("bookshelf"),
        "search",
        calls=[
            {"q": "dune"},
            {"q": "herbert", "t": "book"},
            {"q": "dune", "t": "film"},
            {"path": "search/q?"},
        ],
    )
    assert answer == (
        "[1] read retry=none\nbooks for dune\n\n"
        "[2] read retry=none\nbooks for herbert\n\n"
        "[3] refused error=\"NotFound\" retry=fix\n[error:NotFound] nothing installed here finds the kind 'film'\n"
        "next: kinds: book\n\n"
        "[4] read retry=none\nsearch/q for shelf (string; required): A word of the title,"
        ' e.g. "dune".'
    )


def test_a_list_of_calls_that_is_not_one_is_refused_whole_and_runs_nothing(dispatch):
    """A malformed envelope yields one refusal without invocation."""
    server = dispatch.server("bookshelf")
    one = {"path": "shelf/show", "book": "b1"}
    form = 'next: {"calls": [{"path": "<package>/<action>", ...}, ...]}'
    assert call(server, "get", calls=[one], path="shelf/show") == (
        '[error:BadInput] "calls" stands alone: each call inside it has its own'
        f' "path" and arguments\n{form}'
    )
    assert call(server, "get", calls=[]) == (
        f'[error:BadInput] "calls" is a list of one or more calls\n{form}'
    )
    assert call(server, "get", calls=[one] * 21) == (
        "[error:BadInput] 21 calls in one; the limit is 20\n"
        "next: nothing was done; send them in smaller lists"
    )
    assert call(server, "get", calls=[{"calls": [one]}]).endswith(
        '[error:BadInput] a call inside "calls" is one call: it'
        ' cannot hold "calls" itself'
    )
    assert CALLS == []


def test_a_list_of_searches_that_is_not_one_is_refused_in_the_form_of_a_search(
    dispatch,
):
    server = dispatch.server("bookshelf")
    form = 'next: {"calls": [{"q": "<words>", ...}, ...]}'
    assert call(server, "search", calls=[{"q": "dune"}], q="herbert") == (
        '[error:BadInput] "calls" stands alone: each call inside it has its own'
        f' "q" and arguments\n{form}'
    )
    not_lists: tuple[Any, ...] = ([], {"q": "dune"})
    for calls in not_lists:
        assert call(server, "search", calls=calls) == (
            f'[error:BadInput] "calls" is a list of one or more calls\n{form}'
        )
    assert call(server, "search", calls='[{"q": "dune" "t": "book"}]') == (
        '[error:BadInput] "calls" is not JSON: `,` or `}` is expected at character 15'
        f"\n{form}"
    )
    assert CALLS == []


def test_a_call_through_the_wrong_tool_is_refused_and_names_the_right_one(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", path="shelf/add", title="Emma") == (
        "[error:BadInput] shelf/add goes through the `create` tool, not `get`\n"
        "next: nothing was done; send the same call with `create`"
    )
    assert call(server, "create", path="shelf/remove", book="b1") == (
        "[error:BadInput] shelf/remove goes through the `destroy` tool, not"
        " `create`\nnext: nothing was done; send the same call with `destroy`"
    )
    assert call(server, "search", path="shelf/show", book="b1") == (
        "[error:BadInput] shelf/show goes through the `get` tool, not `search`\n"
        "next: nothing was done; send the same call with `get`"
    )
    assert CALLS == []


def test_the_search_as_a_path_of_another_tool_is_refused_and_names_the_call(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", path="search", q="dune", t="book") == (
        "[error:BadInput] the search is a tool of its own, `search`, not a path of"
        ' `get`\nnext: nothing was done; send search {"q": "dune", "t": "book"}'
    )
    assert call(server, "get", path="search") == (
        "[error:BadInput] the search is a tool of its own, `search`, not a path of"
        " `get`\nnext: nothing was done; send search {}"
    )
    assert CALLS == []


def test_what_a_call_gets_wrong_is_said_from_the_signature(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", path="shelf/show", colour="red") == (
        "[error:BadInput] shelf/show: unknown argument `colour`; `book` is missing\n"
        'next: shelf/show(book); the path "shelf/show?" explains them'
    )
    assert call(server, "get", path="shelf/lend", book="b1") == (
        "[error:NotFound] shelf has no action 'lend'\n"
        'next: the path "shelf/?" lists its actions'
    )
    assert call(server, "get", path="attic/show") == (
        "[error:NotFound] no package 'attic' is installed here\nnext: installed: shelf"
    )
    for arguments in ({}, {"book": "b1"}, {"path": 5}, {"path": "shelf"}):
        assert call(server, "get", **arguments).startswith("[error:BadInput] a ")
    assert CALLS == []


def test_an_action_that_refuses_a_call_is_answered_with_its_code_and_its_hint(
    dispatch,
):
    assert call(dispatch.server("bookshelf"), "get", path="shelf/show", book="b99") == (
        "[error:NotFound] no book has the id 'b99'\n"
        'next: get {"path": "shelf/list"} lists the books'
    )


def test_an_action_that_fails_is_answered_without_its_details_and_logged(
    dispatch, caplog
):
    """Only the host log contains the internal failure."""
    answer = call(dispatch.server("bookshelf"), "get", path="shelf/show", book="b13")
    assert answer == (
        "[error:Internal] something went wrong on the server\nnext: try again later"
    )
    assert "fell over" not in answer and "books.db" not in answer
    (record,) = [one for one in caplog.records if one.name == "mcp_dispatch"]
    assert "invoke" in record.getMessage()
    assert record.levelname == "ERROR"
    assert "the shelf fell over: /var/lib/books.db is locked" in caplog.text


def test_a_structured_payload_survives_the_mcp_round_trip(dispatch):
    """JSON payloads retain their shape in the ordered outcome."""

    class Odd(Plugin):
        """Odd."""

        @action(GET)
        def go(self, call: Any) -> list[str]:
            """Go."""
            return ["not", "text"]

    dispatch.add("odd", Odd)
    (reply,) = results(dispatch.server("bookshelf"), ("get", {"path": "odd/go"}))
    assert not reply.isError
    assert reply.structuredContent["items"][0]["payload"] == ["not", "text"]


def test_json_sent_as_text_is_repaired_and_the_answer_says_so(dispatch):
    server = dispatch.server("bookshelf")
    assert call(
        server, "create", path="shelf/add", title="Dune", tags="['sf', classic]"
    ) == (
        "note: JSON sent as text was repaired: `tags` (single quotes, unquoted text"
        " `classic`). Check that the call below did what you meant.\n"
        "added Dune [sf, classic]"
    )
    # what is JSON already is read as it is and nothing is noted
    answer = call(
        server, "create", path="shelf/add", title="Dune", tags='["sf", "classic"]'
    )
    assert answer == "added Dune [sf, classic]"
    # what would need a guess is not repaired: the argument is refused as it came
    assert call(
        server, "create", path="shelf/add", title="Dune", tags="[sf classic]"
    ) == (
        "[error:BadInput] shelf/add: `tags`: Input should be a valid list (list of"
        ' string)\nnext: shelf/add(title, tags=null); the path "shelf/add?" explains'
        " them"
    )


def test_a_list_of_calls_sent_as_text_is_repaired_and_the_answer_says_so(dispatch):
    """Envelope repairs appear once beside the first decision."""
    server = dispatch.server("bookshelf")
    for calls, note in [
        (
            '[{path: "shelf/add", title: Dune}, {"path": "shelf/add", "title": "Emma"}',
            '"calls" (unquoted key `path`, unquoted key `title`, unquoted text `Dune`, missing closing `]`)',
        ),
        (
            [
                {"path": "shelf/add", "title": "Dune"},
                "{'path':'shelf/add','title':'Emma'}",
            ],
            "call 2 (single quotes)",
        ),
        (
            '[{"path":"shelf/add","title":"Dune"},{"path":"shelf/add","title":"Emma"}]',
            "",
        ),
    ]:
        answer = call(server, "create", calls=calls)
        assert answer.count("committed receipt=") == 2
        assert answer.index("added Dune") < answer.index("added Emma")
        if note:
            assert f"note: JSON sent as text was repaired: {note}." in answer
        else:
            assert "repaired" not in answer
    assert call(server, "create", calls='[{"path": "shelf/add" "title": "Dune"}]') == (
        '[error:BadInput] "calls" is not JSON: `,` or `}` is expected at character 23'
        '\nnext: {"calls": [{"path": "<package>/<action>", ...}, ...]}'
    )


def test_a_call_sent_as_text_that_is_repaired_and_then_refused_counts_as_failed(
    dispatch,
):
    """A repair note does not affect the refusal status."""
    answer = call(
        dispatch.server("bookshelf"),
        "create",
        calls=["{path: 'shelf/add', title: Dune, colour: red}"],
    )
    # one call that failed: there are no others it could have stopped
    assert answer == (
        "note: JSON sent as text was repaired: call 1 (unquoted key `path`, single"
        " quotes, unquoted key `title`, unquoted text `Dune`, unquoted key `colour`,"
        " unquoted text `red`). Check that the call below did what you meant.\n"
        "[error:BadInput] shelf/add: unknown argument `colour`\n"
        'next: shelf/add(title, tags=null); the path "shelf/add?" explains them'
    )
    assert CALLS == []


def test_an_argument_that_is_repaired_for_a_call_its_action_refuses_counts_as_failed(
    dispatch,
):
    """A refusal stops subsequent writes despite successful preparation."""

    class Lists(Plugin):
        """Reading lists."""

        @action(CREATE)
        def add(self, call: Any, *, books: list[str]) -> str:
            """Start a reading list.

            Args:
                books: The ids of its books, e.g. ["b1", "b2"].
            """
            if "b99" in books:
                raise DispatchError("NotFound", "no book has the id 'b99'")
            return f"a list of {len(books)}"

    dispatch.add("lists", Lists)
    server = dispatch.server("bookshelf")
    note = (
        "note: JSON sent as text was repaired: `books` (single quotes, unquoted text"
        " `{id}`). Check that the call below did what you meant.\n"
    )
    refusal = note.format(id="b99") + "[error:NotFound] no book has the id 'b99'"
    # alone, the refusal comes after what was repaired
    assert call(server, "create", path="lists/add", books="['b1', b99]") == refusal
    # among several, it is counted as the failure it is
    answer = call(
        server,
        "create",
        calls=[
            {"path": "lists/add", "books": "['b1', b99]"},
            {"path": "lists/add", "books": "['b1', b2]"},
            {"path": "lists/add", "books": ["b1"]},
        ],
    )
    assert answer == (
        f'[1] refused error="NotFound" retry=fix\n{refusal}\n\n'
        "[2] unstarted retry=none\n\n[3] unstarted retry=none"
    )
    assert (
        call(server, "create", calls=[{"path": "lists/add", "books": "['b1', b99]"}])
        == refusal
    )


# --- what an action gets as `call` ----------------------------------------------


def test_without_a_factory_an_action_gets_none_as_its_call(dispatch):
    call(dispatch.server("bookshelf"), "get", path="shelf/show", book="b1")
    assert CALLS == [("show", None)]


def test_an_action_gets_what_the_hosts_factory_makes_of_the_context(dispatch):
    """Each local item uses the context of its containing request."""
    seen: list[Any] = []

    def make(ctx: Any) -> dict[str, Any]:
        seen.append(ctx)
        return {"who": "mira", "request": ctx.request_id}

    server = dispatch.server("bookshelf", host=context_factory(make))
    results(
        server,
        ("get", {"path": "shelf/show", "book": "b1"}),
        ("search", {"q": "dune"}),
        # Help and preflight refusals never enter a local context.
        ("get", {"path": "shelf/show?"}),
        ("get", {"path": "shelf/add", "title": "Emma"}),
        (
            "create",
            {"calls": [{"path": "shelf/add", "title": title} for title in "ab"]},
        ),
    )
    assert [name for name, _ in CALLS] == ["show", "find", "add", "add"]
    assert all(isinstance(ctx, Context) for ctx in seen) and len(seen) == 4
    assert [made["who"] for _, made in CALLS] == ["mira"] * 4
    # one request, one context: the two calls sent in one share theirs
    requests = [made["request"] for _, made in CALLS]
    assert len(set(requests)) == 3 and requests[2] == requests[3]


def test_a_factory_that_refuses_or_fails_is_answered_like_an_action(dispatch, caplog):
    """Broken authentication prevents every invocation."""

    def refuse(ctx: Any) -> Any:
        raise DispatchError("Forbidden", "sign in first")

    def fail(ctx: Any) -> Any:
        raise KeyError("no session for token t0p-s3cret")

    server = dispatch.server("bookshelf", host=refuse)
    assert call(server, "get", path="shelf/show", book="b1") == (
        "[error:Forbidden] sign in first"
    )
    server = dispatch.server("bookshelf", host=fail)
    answer = call(server, "get", path="shelf/show", book="b1")
    assert answer == ("[error:Internal] cannot establish a request host")
    assert "t0p-s3cret" in caplog.text and CALLS == []


def test_each_call_runs_in_a_worker_thread(dispatch):
    """The local context and action use the same worker."""
    threads: list[int] = []

    def make(ctx: Any) -> None:
        threads.append(threading.get_ident())

    class Clock(Plugin):
        """Where a call runs."""

        @action(GET)
        def thread(self, call: Any) -> str:
            """Say which thread runs the call."""
            threads.append(threading.get_ident())
            return "ran"

    dispatch.add("clock", Clock)
    assert (
        call(
            dispatch.server("b", host=context_factory(make)), "get", path="clock/thread"
        )
        == "ran"
    )
    assert len(threads) == 2 and threads[0] == threads[1] != threading.get_ident()


def test_the_reference_plugin_serves_its_host_over_mcp(stock, store):
    """The reference plugin returns the same payloads through the local adapter."""
    dispatch = Dispatch(skill_search="words")
    dispatch.add("stock", stock)
    server = dispatch.server("labkit", host=context_factory(lambda ctx: store))
    gloves = {"item": "nitrile gloves M", "count": 12, "unit": "boxes"}
    answers = [
        result.structuredContent["items"][0]["payload"]
        for result in results(
            server,
            ("search", {"q": "how many of an item are left?", "t": "skill"}),
            ("get", {"path": "skill/get", "name": "keep-stock"}),
            ("create", {"path": "stock/set", **gloves}),
            ("search", {"q": "gloves", "t": "item"}),
            ("get", {"path": "stock/show", "item": "nitrile gloves M"}),
            ("get", {"path": "stock/show", "item": "pipette tips"}),
            ("create", {"path": "stock/set", "item": "pipette tips", "count": -1}),
        )
    ]
    assert answers == [
        "- keep-stock (stock): Keep the stock up to date: record what was used up"
        " or delivered so that the count is right\n"
        'next: get {"path": "skill/get", "name": "<name>"} reads one',
        dispatch.skill("keep-stock"),
        "nitrile gloves M: 12 boxes",
        "- nitrile gloves M: 12 boxes",
        "nitrile gloves M: 12 boxes",
        "[error:NotFound] nothing called 'pipette tips' is in stock\n"
        'next: search {"q": "gloves", "t": "item"} finds items by a word',
        "[error:BadInput] a count cannot be below zero",
    ]
    assert json.loads(store.file.read_text(encoding="utf-8")) == {
        "stock": {"nitrile gloves M": {"count": 12, "unit": "boxes"}}
    }


# --- a host with its own tools, a host with its own server -----------------------


class Notes(Plugin):
    """Notes."""

    @action("read")
    def show(self, call: Any, *, note: str) -> str:
        """Show a note.

        Args:
            note: The note's id, e.g. "n1".
        """
        return f"{note}: buy milk"

    @action("write")
    def add(self, call: Any, *, text: str) -> str:
        """Add a note.

        Args:
            text: What it says, e.g. "buy milk".
        """
        return f"noted: {text}"

    @searches(kinds=["note"])
    def find(self, call: Any, *, q: str) -> str:
        """Find notes.

        Args:
            q: A word, e.g. "milk".
        """
        return f"notes for {q}"


def notes() -> Dispatch:
    tools = [
        Tool("write", "Write a note. The call is one JSON object."),
        Tool("read", "Read the notes. Changes nothing.", writes=False),
    ]
    dispatch = Dispatch(tools, search="Search the notes.")
    dispatch.add("notes", Notes)
    return dispatch


def test_a_host_with_its_own_tools_shows_them_in_place_of_the_standard_ones():
    server = notes().server("notes")
    tools = listed(server)
    assert [(tool.name, tool.description) for tool in tools] == [
        ("read", "Read the notes. Changes nothing."),
        ("search", "Search the notes."),
        ("write", "Write a note. The call is one JSON object."),
    ]
    assert [tool.annotations.readOnlyHint for tool in tools] == [True, True, False]
    assert tools[2].annotations.destructiveHint is False
    assert list(tools[0].inputSchema["properties"]) == ["path", "calls"]
    assert list(tools[1].inputSchema["properties"]) == ["q", "t", "calls"]


def test_a_host_with_its_own_tools_is_called_through_them():
    server = notes().server("notes")
    assert call(server, "read", path="notes/show", note="n1") == "n1: buy milk"
    assert call(server, "write", path="notes/add", text="buy milk") == (
        "noted: buy milk"
    )
    assert call(server, "search", q="milk", t="note") == "notes for milk"
    assert call(server, "read", path="notes/add", text="buy milk") == (
        "[error:BadInput] notes/add goes through the `write` tool, not `read`\n"
        "next: nothing was done; send the same call with `write`"
    )
    assert "Tools: `write` (writes), `read` (reads)." in call(server, "read", path="?")
    assert call(server, "read", path="skill/list") == "No skills are installed here."
    # a standard tool this host does not have is no tool of its server
    (result,) = results(server, ("get", {"path": "notes/show", "note": "n1"}))
    assert result.isError and result.content[0].text == "Unknown tool: get"


def test_a_host_mounts_the_tools_on_its_own_server_and_runs_each_call_itself(
    dispatch,
):
    """Mounted dispatch and ordinary FastMCP tools coexist."""
    seen: list[tuple[Any, ...]] = []

    async def run(ctx: Any, bound: Bound) -> Outcome:
        seen.append(
            (bound.tool.name, bound.tool.writes, bound.action.path, bound.params)
        )
        assert isinstance(ctx, Context)
        text = "host: " + bound.run({"transaction": bound.tool.writes})
        if bound.tool.writes:
            return Outcome("committed", text, receipt="saved")
        return Outcome("read", text)

    dispatch.add("films", Films)
    dispatch.add_initial_message("You keep the lab's bookshelf.")
    server = FastMCP("own", instructions=dispatch.initial_message)

    @server.tool()
    def ping() -> str:
        """Answer."""
        return "pong"

    assert dispatch.mount(server, async_factory(run)) is None
    assert connect(server).instructions == "You keep the lab's bookshelf."
    assert [tool.name for tool in listed(server)] == [
        "ping",
        "get",
        "search",
        "create",
        "destroy",
        "share",
    ]
    (pong,) = results(server, ("ping", {}))
    assert pong.content[0].text == "pong"
    assert call(server, "get", path="shelf/show", book="b1") == "host: b1: Dune"
    assert call(server, "create", path="shelf/add", title="Emma", tags='["a"]') == (
        "host: added Emma [a]"
    )
    assert call(server, "destroy", path="shelf/remove", book="b1") == (
        "host: b1 is gone"
    )
    assert call(server, "search", q="dune") == (
        "host: [films]\nfilms for dune\n\n[shelf]\nbooks for dune"
    )
    assert seen == [
        ("get", False, "shelf/show", {"book": "b1"}),
        ("create", True, "shelf/add", {"title": "Emma", "tags": ("a",)}),
        ("destroy", True, "shelf/remove", {"book": "b1"}),
        ("search", False, "search", {"q": "dune"}),
    ]
    assert CALLS == [
        ("show", {"transaction": False}),
        ("add", {"transaction": True}),
        ("remove", {"transaction": True}),
        ("find", {"transaction": False}),
    ]
    # help and a refused call are answered by the dispatcher: the host runs nothing
    assert call(server, "get", path="shelf/show?").startswith("shelf/show (tool: get)")
    assert call(server, "get", path="shelf/add", title="Emma").startswith(
        "[error:BadInput] shelf/add goes through the `create` tool"
    )
    assert len(seen) == 4


def test_a_mounted_host_answers_its_actions_errors_as_it_sees_fit(dispatch):
    """The host reports a known refusal and hides unhandled exceptions."""

    async def run(ctx: Any, bound: Bound) -> Outcome:
        try:
            return Outcome("read", bound.run(None))
        except DispatchError as exc:
            return Outcome("refused", exc.render(), error=exc.code, retry="fix")

    server = FastMCP("own")
    dispatch.mount(
        server, async_factory(run), example_path="shelf/show", open_world=True
    )
    assert call(server, "get", path="shelf/show", book="b99").startswith(
        "[error:NotFound] no book has the id 'b99'\nnext: "
    )
    (get, *_) = listed(server)
    assert '"shelf/show"' in get.inputSchema["properties"]["path"]["description"]
    assert get.annotations.openWorldHint is True
    # what the host's `run` does not catch is the server's to report
    (result,) = results(server, ("get", {"path": "shelf/show", "book": "b13"}))
    assert result.isError and "the shelf fell over" not in result.content[0].text


def test_a_mounted_host_can_confirm_a_rollback_and_report_the_refusal(
    dispatch,
):
    """The client sees an explicit refusal even when other reads succeed."""
    rolled_back: list[str] = []

    async def run(ctx: Any, bound: Bound) -> Outcome:
        try:  # as a host does whose transaction rolls back on any exception
            return Outcome("read", bound.run(None))
        except DispatchError as exc:
            rolled_back.append(bound.action.path)
            return Outcome("refused", exc.render(), error=exc.code, retry="fix")

    server = FastMCP("own")
    dispatch.mount(server, async_factory(run))
    (result,) = results(server, ("get", {"path": "shelf/show", "book": "b99"}))
    assert result.isError
    assert result.content[0].text.startswith(
        "[error:NotFound] no book has the id 'b99'\nnext: "
    )
    assert rolled_back == ["shelf/show"]
    # in a list of calls it is one that failed, and the others still run
    said = call(
        server,
        "get",
        calls=[
            {"path": "shelf/show", "book": "b99"},
            {"path": "shelf/show", "book": "b1"},
        ],
    )
    assert said.startswith('[1] refused error="NotFound" retry=fix\n[error:NotFound] ')
    assert said.endswith("[2] read retry=none\nb1: Dune")


def test_native_attachments_survive_an_error_looking_success(dispatch):
    """Image bytes and text survive independently of the payload display budget."""
    from mcp.types import ImageContent, TextContent

    image = ImageContent(type="image", mimeType="image/png", data="YWJj")
    text = TextContent(type="text", text="[error:Marker] this is data")
    host = Host(
        lambda tool, path: True,
        lambda bound: None,
        lambda bound: Outcome("read", [text, image]),
    )
    server = dispatch.server("mixed", host=lambda ctx: host)
    (reply,) = results(server, ("get", {"path": "shelf/show", "book": "b1"}))
    assert not reply.isError
    shown, attached = reply.content
    assert attached == image and shown.text == text.text + "\n[image attachment 1]"
    assert reply.structuredContent["items"][0]["status"] == "read"


def test_an_async_host_runs_on_the_request_loop_and_stops_writes_on_cancellation(
    dispatch,
):
    """Async hosts run directly on the request loop without blocking a worker thread."""
    threads = []
    trace = []
    owner = threading.get_ident()

    async def perform(bound):
        assert threading.get_ident() == owner
        title = bound.params["title"]
        trace.append("start " + title)
        await anyio.sleep(0)
        if title == "B":
            raise anyio.get_cancelled_exc_class()()
        trace.append("commit " + title)
        return Outcome("committed", "saved", receipt="R1")

    def factory(ctx):
        threads.append(threading.get_ident())

        def authorize(bound):
            threads.append(threading.get_ident())
            trace.append("authorize " + bound.params["title"])

        return Host(lambda tool, path: True, authorize, perform)

    server = dispatch.server("async", host=factory)
    calls = [{"path": "shelf/add", "title": title} for title in "ABC"]
    (result,) = results(server, ("create", {"calls": calls}))
    assert trace == [
        "authorize A",
        "authorize B",
        "authorize C",
        "start A",
        "commit A",
        "start B",
    ]
    assert len(threads) == 4 and owner not in threads
    assert result.isError
    first, second, last = result.structuredContent["items"]
    assert first["receipt"] == "R1"
    assert (second["status"], second["retry"]) == ("unknown", "reconcile")
    assert last["status"] == "unstarted"


def test_cancellation_of_a_read_is_a_failure(dispatch):
    """Losing a read cannot create an uncertain write."""

    async def read(context, bound):
        raise anyio.get_cancelled_exc_class()()

    server = dispatch.server("async", host=async_factory(read))
    (result,) = results(server, ("get", {"path": "shelf/show", "book": "b1"}))
    assert result.isError
    assert result.structuredContent["items"][0]["status"] == "failed"


def test_discovery_and_tool_calls_share_no_visibility_between_principals():
    """Filter examples, descriptions, help and tool names on each request."""
    from mcp.types import PaginatedRequestParams, RequestParams

    dispatch = Dispatch(
        [
            Tool("get", "See shelf/add", writes=False),
            Tool("create", "Write"),
            Tool("destroy", "Remove"),
        ]
    )
    dispatch.add("shelf", Shelf)

    def factory(context):
        meta = context.request_context.meta
        public = meta is not None and meta.progressToken == "public"
        return Host(
            lambda tool, path: public or (tool != "create" and path != "shelf/add"),
            lambda bound: None,
            lambda bound: Outcome("committed", "saved", receipt="R1"),
        )

    server = dispatch.server("restricted", host=factory, example_path="shelf/add")

    async def client_for(name):
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            info = RequestParams.Meta(progressToken=name)
            page = await client.list_tools(params=PaginatedRequestParams(_meta=info))
            assert ("create" in [t.name for t in page.tools]) == (name == "public")
            assert ("shelf/add" in page.model_dump_json()) == (name == "public")
            meta = {"progressToken": name}
            help_reply = await client.call_tool(
                "get", {"path": "shelf/add?"}, meta=meta
            )
            assert help_reply.isError == (name != "public")
            reply = await client.call_tool(
                "create", {"path": "shelf/add", "title": "Dune"}, meta=meta
            )
            if name == "public":
                assert not reply.isError
            else:
                assert reply.isError and reply.content[0].text == "Unknown tool: create"

    async def session():
        async with anyio.create_task_group() as group:
            for name in ("public", "limited"):
                group.start_soon(client_for, name)

    anyio.run(session)
    assert dispatch.registry.tools["get"].description == "See shelf/add"


def test_discovery_fails_closed_for_an_invalid_host(dispatch, caplog):
    """A failing discovery host surfaces an MCP error without leaking secrets or tools."""
    from mcp.shared.exceptions import McpError

    def broken(ctx: Any) -> Any:
        raise RuntimeError("token=s3cr3t-value")

    def refused(ctx: Any) -> Any:
        raise DispatchError("Forbidden", "sign in first")

    for factory, expected in (
        (lambda ctx: None, "Cannot establish a discovery host"),
        (broken, "Cannot establish a discovery host"),
        (refused, "[error:Forbidden] sign in first"),
    ):
        server = dispatch.server("broken", host=factory, example_path="shelf/show")
        with pytest.raises(ExceptionGroup) as caught:
            listed(server)
        # Unwrap nested anyio task-group exceptions to the leaf McpError.
        leaf: BaseException = caught.value
        while isinstance(leaf, BaseExceptionGroup):
            leaf = leaf.exceptions[0]
        assert isinstance(leaf, McpError)
        assert expected in str(leaf)
        assert "shelf/show" not in str(leaf)
        assert "s3cr3t-value" not in str(leaf)
    assert "s3cr3t-value" in caplog.text


def test_direct_fastmcp_calls_expose_only_the_mounted_request_scope(dispatch):
    """The convenience API and protocol see the same mounted tools."""
    server = FastMCP("host")

    @server.tool()
    def ping() -> str:
        """Respond."""
        return "pong"

    def factory(context):
        return Host(
            lambda tool, path: tool != "create",
            lambda bound: None,
            lambda bound: Outcome("read", "done"),
        )

    native = server.call_tool
    dispatch.mount(server, factory)

    async def direct():
        assert [t.name for t in await server.list_tools()] == [
            "ping",
            "get",
            "search",
            "destroy",
            "share",
        ]
        pong = await server.call_tool("ping", {})
        assert pong == await native("ping", {})
        result = await server.call_tool("get", {"path": "shelf/show", "book": "b1"})
        assert isinstance(result, CallToolResult) and not result.isError
        assert result.structuredContent["items"][0]["payload"] == "done"

    anyio.run(direct)


@pytest.mark.parametrize("denied", ["skill/search", "skill/get"])
def test_scoped_tool_discovery_omits_disabled_guide_examples(dispatch, denied):
    """The default search description and schema must both omit this example."""

    def factory(context):
        return Host(
            lambda tool, path: path != denied,
            lambda _: None,
            lambda _: pytest.fail("started"),
        )

    server = dispatch.server("limited", host=factory)
    search = next(tool for tool in listed(server) if tool.name == "search")
    assert "skill" not in str(search.description)
    assert "skill" not in search.inputSchema["properties"]["t"]["description"]


# --- mount options, async concurrency, deadlines, and wire transport ------------


def test_top_level_exports_include_local_host_render_and_mount_options():
    """Public package root exports local_host, render, and MountOptions."""
    import mcp_dispatch

    for name in ("local_host", "render", "MountOptions"):
        assert name in mcp_dispatch.__all__
    shown = render([Outcome("read", "ok")])
    assert shown.text == "ok" and shown.success
    assert isinstance(local_host(lambda: nullcontext(None)), Host)
    assert MountOptions().write_batch == "atomic"


def test_mount_options_rejects_invalid_values():
    """MountOptions validates policy literals, concurrency, and deadline arguments."""
    with pytest.raises(ValueError, match="write_batch"):
        MountOptions(write_batch="other")
    with pytest.raises(ValueError, match="direct_call_result"):
        MountOptions(direct_call_result="raw")
    with pytest.raises(ValueError, match="max_concurrent_batches"):
        MountOptions(max_concurrent_batches=0)
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="deadline_s"):
            MountOptions(deadline_s=bad)
    with pytest.raises(ValueError, match="on_deadline"):
        MountOptions(on_deadline=lambda n, a, c: Outcome("read", "ok"))


def test_tool_meta_and_wrap_call_hooks_on_mount_with(dispatch):
    """MountOptions attaches per-tool _meta and wraps dispatch calls cleanly."""
    seen: list[tuple[str, dict[str, Any]]] = []

    async def wrap(name: str, arguments: Any, ctx: Any, call_next: Any) -> Any:
        assert isinstance(ctx, Context)
        seen.append((name, dict(arguments)))
        return await call_next()

    opts = MountOptions(
        tool_meta={"anthropic/alwaysLoad": True},
        wrap_call=wrap,
        example_path="shelf/show",
    )
    server = dispatch.server_with("meta-host", options=opts)
    tools = listed(server)
    assert tools and all(t.meta == {"anthropic/alwaysLoad": True} for t in tools)
    assert all(
        t.model_dump(by_alias=True, exclude_none=True)["_meta"]
        == {"anthropic/alwaysLoad": True}
        for t in tools
    )
    assert call(server, "get", path="shelf/show", book="b1") == "b1: Dune"
    assert seen == [("get", {"path": "shelf/show", "book": "b1"})]


def test_write_batch_independent_runs_every_valid_write_item(dispatch):
    """Independent write_batch executes later writes even after an earlier refusal."""
    opts = MountOptions(write_batch="independent")
    server = dispatch.server_with("indep", options=opts)
    tools = {t.name: t for t in listed(server)}
    assert (
        "Each runs on its own"
        in tools["create"].inputSchema["properties"]["calls"]["description"]
    )
    (reply,) = results(
        server,
        (
            "create",
            {
                "calls": [
                    {"path": "shelf/add", "title": "First"},
                    {"path": "shelf/add"},  # missing required title -> refused
                    {"path": "shelf/add", "title": "Third"},
                ]
            },
        ),
    )
    assert reply.isError
    first, second, third = reply.structuredContent["items"]
    assert first["status"] == "committed" and first["payload"] == "added First"
    assert second["status"] == "refused" and second["error"] == "BadInput"
    assert third["status"] == "committed" and third["payload"] == "added Third"


def test_single_text_and_direct_call_result_content(dispatch):
    """single_text unwraps single non-unknown text while direct_call_result returns content."""
    unknown_host = Host(
        lambda t, p: True,
        lambda b: None,
        lambda b: Outcome("unknown", "maybe saved", error="Unknown", retry="reconcile"),
    )
    opts = MountOptions(single_text=True, direct_call_result="content")
    server = dispatch.server_with("ergonomics", options=opts)

    # Single committed write WITH receipt preserves receipt in text; retry advice stays visible.
    (committed,) = results(server, ("create", {"path": "shelf/add", "title": "Dune"}))
    assert not committed.isError
    assert "added Dune" in committed.content[0].text
    assert "receipt=" in committed.content[0].text
    assert committed.structuredContent["items"][0]["receipt"] is not None

    # Non-retryable single outcomes without receipt unwrap cleanly to plain text.
    plain_fail_host = Host(
        lambda t, p: True,
        lambda b: None,
        lambda b: Outcome("failed", "plain failure", error="Conflict", retry="none"),
    )
    plain_fail_server = dispatch.server_with(
        "plain-fail", host=lambda ctx: plain_fail_host, options=opts
    )
    (plain_fail,) = results(
        plain_fail_server, ("get", {"path": "shelf/show", "book": "b1"})
    )
    assert plain_fail.isError and plain_fail.content[0].text == "plain failure"

    # Retryable failures keep their decision/retry line visible even with single_text=True.
    retry_host = Host(
        lambda t, p: True,
        lambda b: None,
        lambda b: Outcome("failed", "try again", error="Unavailable", retry="replay"),
    )
    retry_server = dispatch.server_with(
        "retry", host=lambda ctx: retry_host, options=opts
    )
    (retried,) = results(retry_server, ("get", {"path": "shelf/show", "book": "b1"}))
    assert "retry=replay" in retried.content[0].text

    # Multi-item batch keeps full decision envelope text even with single_text=True.
    (batch,) = results(
        server,
        (
            "create",
            {
                "calls": [
                    {"path": "shelf/add", "title": "A"},
                    {"path": "shelf/add", "title": "B"},
                ]
            },
        ),
    )
    assert "[1] committed" in batch.content[0].text

    # Unknown writes never drop their decision status line.
    unk_server = dispatch.server_with(
        "unk", host=lambda ctx: unknown_host, options=opts
    )
    (unk,) = results(unk_server, ("create", {"path": "shelf/add", "title": "X"}))
    assert "[1] unknown" in unk.content[0].text

    # Direct mcp.call_tool returns content blocks when direct_call_result="content".
    async def check_direct() -> None:
        blocks = await server.call_tool("get", {"path": "shelf/show", "book": "b1"})
        assert isinstance(blocks, list) and blocks[0].text == "b1: Dune"

    anyio.run(check_direct)


def test_outcome_extra_content_blocks_are_appended_to_wire_response(dispatch):
    """Extra blocks carried on outcome.content are appended alongside TextContent."""
    from dataclasses import dataclass

    from mcp.types import ImageContent

    @dataclass(frozen=True)
    class RichOutcome(Outcome):
        content: tuple[Any, ...] = ()

    image = ImageContent(type="image", mimeType="image/png", data="YWJj")
    host = Host(
        lambda t, p: True,
        lambda b: None,
        lambda b: RichOutcome("read", "rendered preview", content=(image,)),
    )
    server = dispatch.server("rich", host=lambda ctx: host)
    (reply,) = results(server, ("get", {"path": "shelf/show", "book": "b1"}))
    assert not reply.isError
    assert reply.content[0].text == "rendered preview"
    assert reply.content[1] == image


def test_example_path_discovery_does_not_load_unrelated_entry_points(monkeypatch):
    """Listing tools validates only example_path's package without loading other plugins."""
    from mcp_dispatch import registry as registry_module
    from tests.helpers import Point

    loaded: list[str] = []

    class LazyOther(Plugin):
        """Should stay unloaded during list_tools."""

    def load_other() -> type[Plugin]:
        loaded.append("other")
        return LazyOther

    class LazyPoint(Point):
        def load(self) -> Any:
            return load_other()

    monkeypatch.setattr(
        registry_module,
        "entry_points",
        lambda group: [LazyPoint("other", LazyOther)],
    )
    d = Dispatch()
    d.add("shelf", Shelf)
    d.find_plugins()

    server = d.server("lazy", example_path="shelf/show")
    tools = listed(server)
    assert loaded == []
    get_tool = next(t for t in tools if t.name == "get")
    assert '"shelf/show"' in get_tool.inputSchema["properties"]["path"]["description"]

    # Missing or malformed example_path also leaves unrelated entry points unloaded.
    for bad_example in ("no-slash", "missing/action", "shelf/nope"):
        bad_server = d.server("lazy-bad", example_path=bad_example)
        bad_tools = listed(bad_server)
        bad_get = next(t for t in bad_tools if t.name == "get")
        assert (
            bad_example not in bad_get.inputSchema["properties"]["path"]["description"]
        )
    assert loaded == []


def test_async_host_concurrency_stress_avoids_deadlock_and_honors_limiter(dispatch):
    """Many concurrent async-host calls with inner to_thread work never deadlock and obey max_concurrent_batches."""
    in_flight = 0
    peak = 0

    async def factory(ctx: Any) -> Host:
        async def authorize(bound: Bound) -> None:
            await anyio.sleep(0)

        async def run(bound: Bound) -> Outcome:
            nonlocal in_flight, peak
            in_flight += 1
            peak = max(peak, in_flight)
            try:
                # Inner to_thread work under a tiny 2-worker pool used to deadlock
                # when outer execute also held a worker thread.
                value = await anyio.to_thread.run_sync(bound.invoke, None)
                await anyio.sleep(0.01)
                return Outcome("read", value)
            finally:
                in_flight -= 1

        return Host(lambda t, p: True, authorize, run)

    opts = MountOptions(max_concurrent_batches=3)
    server = dispatch.server_with("stress", host=factory, options=opts)

    async def run_stress() -> list[str]:
        limiter = anyio.to_thread.current_default_thread_limiter()
        original_tokens = limiter.total_tokens
        limiter.total_tokens = 2
        answers: list[str] = [""] * 12
        try:
            async with create_connected_server_and_client_session(
                server._mcp_server
            ) as client:

                async def one(i: int) -> None:
                    res = await client.call_tool(
                        "get", {"path": "shelf/show", "book": f"b{i}"}
                    )
                    assert not res.isError
                    answers[i] = res.structuredContent["items"][0]["payload"]

                async with anyio.create_task_group() as tg:
                    for i in range(12):
                        tg.start_soon(one, i)
        finally:
            limiter.total_tokens = original_tokens
        return answers

    got = anyio.run(run_stress)
    assert got == [f"b{i}: Dune" for i in range(12)]
    assert 1 <= peak <= 3


def test_deadline_fast_call_answers_directly_and_slow_calls_return_promptly(dispatch):
    """Fast calls complete directly under deadline_s while slow async/sync calls return promptly."""
    import time

    from mcp.types import TextContent

    async def slow_or_fast(bound: Bound) -> Outcome:
        if bound.params.get("book") == "slow" or bound.params.get("title") == "slow":
            await anyio.sleep(2.0)
        if bound.tool.writes:
            return Outcome("committed", "saved", receipt="r1")
        return Outcome("read", bound.invoke(None))

    host = Host(lambda t, p: True, lambda b: None, slow_or_fast)
    server = dispatch.server_with(
        "timed", host=lambda ctx: host, options=MountOptions(deadline_s=0.06)
    )

    # Fast call answers directly.
    assert call(server, "get", path="shelf/show", book="b1") == "b1: Dune"

    # Slow read returns DeadlineExceeded promptly.
    t0 = time.monotonic()
    (slow_read,) = results(server, ("get", {"path": "shelf/show", "book": "slow"}))
    assert time.monotonic() - t0 < 0.5
    assert slow_read.isError
    item = slow_read.structuredContent["items"][0]
    assert (item["status"], item["error"], item["retry"]) == (
        "failed",
        "DeadlineExceeded",
        "replay",
    )

    # Slow write returns unknown/reconcile promptly.
    t0 = time.monotonic()
    (slow_write,) = results(server, ("create", {"path": "shelf/add", "title": "slow"}))
    assert time.monotonic() - t0 < 0.5
    assert slow_write.isError
    witem = slow_write.structuredContent["items"][0]
    assert (witem["status"], witem["error"], witem["retry"]) == (
        "unknown",
        "DeadlineExceeded",
        "reconcile",
    )

    # Slow sync host also returns promptly via abandon_on_cancel.
    def sync_slow(bound: Bound) -> Outcome:
        time.sleep(0.4)
        return Outcome("read", "late")

    sync_host = Host(lambda t, p: True, lambda b: None, sync_slow)
    sync_server = dispatch.server_with(
        "sync-timed", host=lambda ctx: sync_host, options=MountOptions(deadline_s=0.05)
    )
    t0 = time.monotonic()
    (sync_reply,) = results(sync_server, ("get", {"path": "shelf/show", "book": "b1"}))
    assert time.monotonic() - t0 < 0.35
    assert sync_reply.structuredContent["items"][0]["error"] == "DeadlineExceeded"

    # Custom on_deadline returning Outcome (background handoff).
    handoff_server = dispatch.server_with(
        "handoff",
        host=lambda ctx: host,
        options=MountOptions(
            deadline_s=0.05,
            on_deadline=lambda name, args, ctx: Outcome("read", f"queued:{name}"),
        ),
    )
    assert call(handoff_server, "get", path="shelf/show", book="slow") == "queued:get"

    # Async on_deadline returning CallToolResult directly.
    async def custom_result(name: str, args: Any, ctx: Any) -> CallToolResult:
        return CallToolResult(
            content=[TextContent(type="text", text=f"custom:{name}")], isError=False
        )

    custom_server = dispatch.server_with(
        "custom-deadline",
        host=lambda ctx: host,
        options=MountOptions(deadline_s=0.05, on_deadline=custom_result),
    )
    (custom_reply,) = results(
        custom_server, ("get", {"path": "shelf/show", "book": "slow"})
    )
    assert not custom_reply.isError and custom_reply.content[0].text == "custom:get"


def test_async_host_authorize_and_run_error_handling(dispatch):
    """Async authorize refusals, invalid returns, and run errors produce safe outcomes."""

    async def bad_auth_refuse(bound: Bound) -> None:
        raise DispatchError("Forbidden", "no access")

    async def bad_auth_return(bound: Bound) -> Any:
        return "not-none"

    async def bad_run_crash(bound: Bound) -> Outcome:
        raise RuntimeError("db exploded")

    async def noop_run(bound: Bound) -> Outcome:
        return Outcome("read", "ok")

    s1 = dispatch.server_with(
        "a1", host=lambda ctx: Host(lambda t, p: True, bad_auth_refuse, noop_run)
    )
    (r1,) = results(s1, ("get", {"path": "shelf/show", "book": "b1"}))
    assert r1.isError and r1.structuredContent["items"][0]["error"] == "Forbidden"

    s2 = dispatch.server_with(
        "a2", host=lambda ctx: Host(lambda t, p: True, bad_auth_return, noop_run)
    )
    (r2,) = results(s2, ("get", {"path": "shelf/show", "book": "b1"}))
    assert r2.isError and r2.structuredContent["items"][0]["error"] == "Unavailable"

    s3 = dispatch.server_with(
        "a3", host=lambda ctx: Host(lambda t, p: True, lambda b: None, bad_run_crash)
    )
    (r3,) = results(s3, ("get", {"path": "shelf/show", "book": "b1"}))
    assert r3.isError and r3.structuredContent["items"][0]["error"] == "Internal"


@pytest.mark.contract
def test_real_mcp_stdio_subprocess_round_trip():
    """A real MCP server over stdio pipes answers initialize, list_tools, and call_tool."""
    import sys

    from mcp.client.stdio import StdioServerParameters, stdio_client

    script = """
from typing import Any
from mcp_dispatch import CREATE, GET, Dispatch, MountOptions, Plugin, action

class Mini(Plugin):
    '''Mini plugin.'''

    @action(GET)
    def echo(self, call: Any, *, msg: str) -> str:
        '''Echo a message.

        Args:
            msg: Text to echo, e.g. "hi".
        '''
        return f"echo:{msg}"

    @action(CREATE)
    def save(self, call: Any, *, name: str) -> str:
        '''Save an item.

        Args:
            name: Item name, e.g. "a".
        '''
        return f"saved:{name}"

d = Dispatch(skill_search="words")
d.add("mini", Mini)
d.add_initial_message("Mini stdio server.")
opts = MountOptions(tool_meta={"anthropic/alwaysLoad": True}, example_path="mini/echo")
d.server_with("mini-stdio", options=opts).run(transport="stdio")
"""

    async def session() -> None:
        params = StdioServerParameters(command=sys.executable, args=["-c", script])
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as client:
                init = await client.initialize()
                assert init.serverInfo.name == "mini-stdio"
                assert init.instructions == "Mini stdio server."
                tools = (await client.list_tools()).tools
                assert [t.name for t in tools] == [
                    "get",
                    "search",
                    "create",
                    "destroy",
                    "share",
                ]
                assert all(t.meta == {"anthropic/alwaysLoad": True} for t in tools)
                got = await client.call_tool("get", {"path": "mini/echo", "msg": "ok"})
                assert not got.isError
                assert got.structuredContent["items"][0]["payload"] == "echo:ok"
                saved = await client.call_tool(
                    "create", {"path": "mini/save", "name": "item1"}
                )
                assert not saved.isError
                item = saved.structuredContent["items"][0]
                assert item["status"] == "committed" and item["receipt"] is not None

    anyio.run(session)


def test_mcp_bare_id_routing_respects_host_visibility():
    """MCP bare-id routing scopes visibility before resolving handle prefixes."""

    class Public(Plugin):
        """Public items."""

        get_codes = ("pb",)

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            """Read a public item by id.

            Args:
                id: Public handle, e.g. "pb1".
            """
            return f"pub:{id}"

    class Secret(Plugin):
        """Secret items."""

        get_codes = ("sc",)

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            """Read a secret item by id.

            Args:
                id: Secret handle, e.g. "sc1".
            """
            return f"sec:{id}"

    d = Dispatch(skill_search="words")
    d.add("public", Public)
    d.add("secret", Secret)
    host = Host(
        visible=lambda tool, path: not path.startswith("secret/"),
        authorize=lambda bound: None,
        run=lambda bound: Outcome("read", bound.invoke(None)),
    )
    server = d.server_with("scoped-get", host=lambda _ctx: host)

    ok, hidden = results(server, ("get", {"id": "pb1"}), ("get", {"id": "sc1"}))
    assert not ok.isError
    assert ok.structuredContent["items"][0]["payload"] == "pub:pb1"
    assert hidden.isError
    assert "secret" not in hidden.content[0].text.lower()
    assert hidden.structuredContent["items"][0]["error"] == "BadInput"


def test_falsy_host_factory_does_not_fall_back_to_local_host(dispatch):
    """A falsy callable host factory is honored rather than replaced by local_host."""

    class FalsyFactory:
        def __bool__(self) -> bool:
            return False

        def __call__(self, _ctx: Any) -> Host:
            return Host(
                lambda _t, _p: True,
                lambda _b: (_ for _ in ()).throw(DispatchError("Forbidden", "denied")),
                lambda _b: Outcome("committed", "unexpected", receipt="BAD"),
            )

    server = dispatch.server_with("falsy", host=FalsyFactory())
    (reply,) = results(server, ("create", {"path": "shelf/add", "title": "Dune"}))
    assert reply.isError
    assert reply.structuredContent["items"][0]["error"] == "Forbidden"
    assert reply.structuredContent["items"][0]["receipt"] is None


def test_deadline_preserves_committed_receipts_and_batch_arity(dispatch):
    """Deadline expiry preserves earlier receipts, marks interrupted/unstarted, and passes partial outcomes."""
    from mcp.types import TextContent

    async def run(bound: Bound) -> Outcome:
        title = bound.params["title"]
        if title == "B":
            await anyio.sleep(0.3)
        return Outcome("committed", f"saved {title}", receipt=f"R-{title}")

    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]
    factory = lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, run)  # noqa: E731

    server = dispatch.server_with(
        "dl-preserve", host=factory, options=MountOptions(deadline_s=0.05)
    )
    (reply,) = results(server, ("create", {"calls": calls}))
    assert reply.isError
    first, second, third = reply.structuredContent["items"]
    assert (first["status"], first["receipt"]) == ("committed", "R-A")
    assert (second["status"], second["error"], second["retry"]) == (
        "unknown",
        "DeadlineExceeded",
        "reconcile",
    )
    assert third["status"] == "unstarted"

    # 4-arg on_deadline receives partial outcomes with committed receipt intact.
    seen_partial: list[list[Outcome]] = []

    def on_dl_4(name: str, args: Any, ctx: Any, partial: list[Outcome]) -> Outcome:
        seen_partial.append(list(partial))
        return Outcome(
            "unknown", "handoff-B", error="DeadlineExceeded", retry="reconcile"
        )

    s4 = dispatch.server_with(
        "dl-4", host=factory, options=MountOptions(deadline_s=0.05, on_deadline=on_dl_4)
    )
    (r4,) = results(s4, ("create", {"calls": calls}))
    assert len(seen_partial) == 1 and seen_partial[0][0].receipt == "R-A"
    assert [i["status"] for i in r4.structuredContent["items"]] == [
        "committed",
        "unknown",
        "unstarted",
    ]
    assert r4.structuredContent["items"][0]["receipt"] == "R-A"
    assert r4.structuredContent["items"][1]["payload"] == "handoff-B"

    # Keyword outcomes= handler and failing post-commit on_deadline both preserve R-A.
    def on_dl_kw(name: str, args: Any, ctx: Any, *, outcomes: list[Outcome]) -> Outcome:
        assert outcomes[0].receipt == "R-A"
        raise RuntimeError("handoff boom")

    skw = dispatch.server_with(
        "dl-kw",
        host=factory,
        options=MountOptions(deadline_s=0.05, on_deadline=on_dl_kw),
    )
    (rkw,) = results(skw, ("create", {"calls": calls}))
    assert rkw.structuredContent["items"][0]["receipt"] == "R-A"
    assert rkw.structuredContent["items"][1]["error"] == "DeadlineExceeded"

    # Legacy 3-arg CallToolResult callback cannot drop committed receipts.
    s3 = dispatch.server_with(
        "dl-3",
        host=factory,
        options=MountOptions(
            deadline_s=0.05,
            on_deadline=lambda n, a, c: CallToolResult(
                content=[TextContent(type="text", text="dropped")], isError=False
            ),
        ),
    )
    (r3,) = results(s3, ("create", {"calls": calls}))
    assert r3.structuredContent["items"][0]["receipt"] == "R-A"


def test_max_concurrent_batches_holds_slot_for_abandoned_sync_worker(dispatch):
    """Abandoning a timed-out sync worker keeps its limiter slot held until it exits."""
    import time

    lock = threading.Lock()
    active = 0
    peak = 0
    started = threading.Event()
    release = threading.Event()

    def slow_run(bound: Bound) -> Outcome:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        started.set()
        release.wait(timeout=1.0)
        with lock:
            active -= 1
        return Outcome("read", "done")

    opts = MountOptions(max_concurrent_batches=1, deadline_s=0.04)
    server = dispatch.server_with(
        "cap-hold",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, slow_run),
        options=opts,
    )

    async def run_both() -> list[CallToolResult]:
        async with create_connected_server_and_client_session(
            server._mcp_server
        ) as client:
            r1 = await client.call_tool("get", {"path": "shelf/show", "book": "b1"})
            assert started.is_set()
            # Worker 1 is still running inside slow_run; second call must wait & time out.
            t0 = time.monotonic()
            r2 = await client.call_tool("get", {"path": "shelf/show", "book": "b2"})
            elapsed = time.monotonic() - t0
            assert elapsed >= 0.03
            release.set()
            await anyio.sleep(0.05)
            # Once worker 1 finishes, slot is released and a third call succeeds cleanly.
            r3 = await client.call_tool("get", {"path": "shelf/show", "book": "b3"})
            return [r1, r2, r3]

    r1, r2, r3 = anyio.run(run_both)
    assert peak == 1
    assert r1.structuredContent["items"][0]["error"] == "DeadlineExceeded"
    assert r2.structuredContent["items"][0]["error"] == "DeadlineExceeded"
    assert not r3.isError and r3.structuredContent["items"][0]["payload"] == "done"


def test_deadline_covers_queue_wait_and_blocking_sync_factory(dispatch):
    """Absolute deadline covers blocking sync factory without stalling the event loop."""
    import time

    release = threading.Event()

    def slow_factory(_ctx: Any) -> Host:
        release.wait(timeout=1.0)
        return Host(
            lambda _t, _p: True, lambda _b: None, lambda _b: Outcome("read", "ok")
        )

    server = dispatch.server_with(
        "slow-fac", host=slow_factory, options=MountOptions(deadline_s=0.05)
    )
    t0 = time.monotonic()
    (reply,) = results(server, ("get", {"path": "shelf/show", "book": "b1"}))
    elapsed = time.monotonic() - t0
    release.set()
    assert elapsed < 0.3
    assert reply.isError
    assert reply.structuredContent["items"][0]["error"] == "DeadlineExceeded"


def test_async_visible_callback_scopes_discovery_and_calls(dispatch):
    """Async visible callbacks are awaited cleanly and enforce strict bool True."""

    async def visible(tool: str, path: str) -> Any:
        await anyio.sleep(0)
        if tool == "destroy":
            return "truthy-not-bool"
        return tool != "create" and path != "shelf/add"

    async def async_factory(_ctx: Any) -> Host:
        return Host(visible, lambda _b: None, lambda _b: Outcome("read", "ok"))

    server = dispatch.server_with("async-vis", host=async_factory)
    names = [t.name for t in listed(server)]
    assert "get" in names and "create" not in names and "destroy" not in names
    ok, hidden = results(
        server,
        ("get", {"path": "shelf/show", "book": "b1"}),
        ("destroy", {"path": "shelf/remove", "book": "b1"}),
    )
    assert not ok.isError and ok.structuredContent["items"][0]["payload"] == "ok"
    assert hidden.isError and hidden.content[0].text == "Unknown tool: destroy"


def test_fully_sync_host_keeps_all_callbacks_on_one_worker_thread(dispatch):
    """Fully sync hosts execute factory, visible, authorize, and run on one worker thread."""
    owner = threading.get_ident()
    seen: list[tuple[str, int]] = []

    def factory(_ctx: Any) -> Host:
        seen.append(("factory", threading.get_ident()))

        def vis(_t: str, _p: str) -> bool:
            seen.append(("visible", threading.get_ident()))
            return True

        def auth(_b: Bound) -> None:
            seen.append(("authorize", threading.get_ident()))

        def run(_b: Bound) -> Outcome:
            seen.append(("run", threading.get_ident()))
            return Outcome("read", "ok")

        return Host(vis, auth, run)

    server = dispatch.server_with("sync-affinity", host=factory)
    (reply,) = results(server, ("get", {"path": "shelf/show", "book": "b1"}))
    assert not reply.isError
    thread_ids = {tid for _, tid in seen}
    assert len(thread_ids) == 1 and owner not in thread_ids
    assert {step for step, _ in seen} == {"factory", "visible", "authorize", "run"}


@pytest.mark.parametrize("is_async", [False, True])
def test_mcp_batch_reads_share_one_get_scope_and_skip_none_foci(is_async):
    """Multi-item MCP read batches share one GetScope.visited and skip None IDs in foci."""
    from mcp_dispatch.registry import current_get

    foci_seen: list[frozenset[str]] = []

    class Notes(Plugin):
        """Notes with shared GetScope."""

        @action(GET)
        def show(self, call: Any, *, id: str | None = None) -> str:
            """Read a note.

            Args:
                id: Optional note id, e.g. "n1".
            """
            scope = current_get()
            assert scope is not None
            foci_seen.append(scope.foci)
            already = id in scope.visited
            if id is not None:
                scope.visited.add(id)
            return f"{id}:seen={already}"

    d = Dispatch(skill_search="words")
    d.add("notes", Notes)

    if is_async:

        async def run(b: Bound) -> Outcome:
            return Outcome("read", b.invoke(None))

        factory: Any = lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, run)  # noqa: E731
    else:
        factory = lambda _ctx: Host(  # noqa: E731
            lambda _t, _p: True,
            lambda _b: None,
            lambda b: Outcome("read", b.invoke(None)),
        )

    server = d.server_with("scope-batch", host=factory)
    (reply,) = results(
        server,
        (
            "get",
            {
                "calls": [
                    {"path": "notes/show", "id": "n1"},
                    {"path": "notes/show", "id": "n1"},
                    {"path": "notes/show"},
                ]
            },
        ),
    )
    assert not reply.isError
    payloads = [i["payload"] for i in reply.structuredContent["items"]]
    assert payloads == ["n1:seen=False", "n1:seen=True", "None:seen=False"]
    assert foci_seen == [frozenset({"n1"})] * 3


def test_cancellation_stops_independent_writes_without_matching_error_name(dispatch):
    """Ordinary Cancelled errors do not truncate batches, while real cancellation halts independent writes."""

    # 1. Ordinary Outcome("failed", error="Cancelled") under a generous deadline does not truncate.
    def ordinary_cancel(bound: Bound) -> Outcome:
        if bound.params["title"] == "B":
            return Outcome("failed", "user declined", error="Cancelled", retry="none")
        return Outcome("committed", f"ok {bound.params['title']}", receipt="R1")

    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]
    s1 = dispatch.server_with(
        "ord-cancel",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, ordinary_cancel),
        options=MountOptions(write_batch="independent", deadline_s=2.0),
    )
    (r1,) = results(s1, ("create", {"calls": calls}))
    assert [i["status"] for i in r1.structuredContent["items"]] == [
        "committed",
        "failed",
        "committed",
    ]

    # 2. Genuine cancellation exception stops remaining writes even under write_batch="independent".
    async def real_cancel(bound: Bound) -> Outcome:
        if bound.params["title"] == "B":
            raise anyio.get_cancelled_exc_class()()
        return Outcome("committed", f"ok {bound.params['title']}", receipt="R1")

    s2 = dispatch.server_with(
        "real-cancel",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, real_cancel),
        options=MountOptions(write_batch="independent"),
    )
    (r2,) = results(s2, ("create", {"calls": calls}))
    assert [i["status"] for i in r2.structuredContent["items"]] == [
        "committed",
        "unknown",
        "unstarted",
    ]


def test_hidden_tool_is_refused_before_resolving_aliases():
    """Calling a hidden tool returns Unknown tool without running package resolve_alias."""
    called: list[str] = []

    class Aliased(Plugin):
        """Plugin tracking resolve_alias calls."""

        def resolve_alias(self, alias: str) -> list[str]:
            called.append(alias)
            return ["item1"]

        @action(CREATE)
        def add(self, call: Any, *, id: str) -> str:
            """Add an item.

            Args:
                id: Target id, e.g. "item1".
            """
            return f"added:{id}"

    d = Dispatch(skill_search="words")
    d.add("aliased", Aliased)
    host = Host(
        visible=lambda tool, _path: tool != "create",
        authorize=lambda _b: None,
        run=lambda b: Outcome("committed", b.invoke(None), receipt="R1"),
    )
    server = d.server_with("no-alias", host=lambda _ctx: host)
    (reply,) = results(server, ("create", {"path": "aliased/add", "id": "@group"}))
    assert reply.isError and reply.content[0].text == "Unknown tool: create"
    assert called == []


def test_response_sanitizes_surrogates_validates_content_and_preserves_commit_on_wrap_error(
    dispatch,
):
    """Lone surrogates and invalid content blocks are handled safely and wrap_call errors preserve receipts."""
    from dataclasses import dataclass

    @dataclass(frozen=True)
    class BadContentOutcome(Outcome):
        content: tuple[Any, ...] = ()

    host = Host(
        lambda _t, _p: True,
        lambda _b: None,
        lambda _b: BadContentOutcome(
            "committed", "bad\ud800text", receipt="R-SURR", content=("not-a-block",)
        ),
    )

    async def failing_wrap(name: str, args: Any, ctx: Any, call_next: Any) -> Any:
        await call_next()
        raise RuntimeError("post-commit logging crash")

    server = dispatch.server_with(
        "resilient",
        host=lambda _ctx: host,
        options=MountOptions(wrap_call=failing_wrap),
    )
    (reply,) = results(server, ("create", {"path": "shelf/add", "title": "Dune"}))
    assert not reply.isError
    assert reply.structuredContent["items"][0]["receipt"] == "R-SURR"
    assert len(reply.content) == 1
    assert reply.model_dump_json()


def test_independent_write_batch_updates_tool_descriptions(dispatch):
    """Independent write_batch rewrites write tool descriptions to avoid atomic stop wording."""
    atomic_tools = {t.name: t for t in listed(dispatch.server_with("a"))}
    indep_tools = {
        t.name: t
        for t in listed(
            dispatch.server_with("i", options=MountOptions(write_batch="independent"))
        )
    }
    assert "stops later writes" in str(atomic_tools["create"].description)
    assert "stops later writes" not in str(indep_tools["create"].description)
    assert "each runs on its own" in str(indep_tools["create"].description)


def test_register_accepts_legacy_example_path_and_open_world_kwargs(dispatch):
    """mcp_tools.register preserves backwards-compatible example_path/open_world kwargs."""
    from mcp_dispatch import mcp_tools

    mcp = FastMCP("legacy")
    mcp_tools.register(
        mcp,
        dispatch.registry,
        lambda _ctx: local_host(lambda: nullcontext(None)),
        example_path="shelf/show",
        open_world=True,
    )
    tools = {t.name: t for t in listed(mcp)}
    assert "shelf/show" in tools["get"].inputSchema["properties"]["path"]["description"]
    assert tools["get"].annotations.openWorldHint is True

    with pytest.raises(TypeError, match="unexpected keyword"):
        mcp_tools.register(
            FastMCP("bad"),
            dispatch.registry,
            lambda _ctx: local_host(lambda: nullcontext(None)),
            bogus=True,  # type: ignore[call-arg]
        )


def test_discovery_degrades_gracefully_with_native_tools_on_host_failure(dispatch):
    """A failing dispatch host during discovery preserves native FastMCP tools."""
    server = FastMCP("mixed")

    @server.tool()
    def ping() -> str:
        """Native health tool."""
        return "pong"

    def broken(_ctx: Any) -> Host:
        raise RuntimeError("auth backend offline")

    dispatch.mount(server, broken)
    tools = listed(server)
    assert [t.name for t in tools] == ["ping"]


def test_mcp_mixed_bare_id_batch_keeps_valid_reads_and_independent_help():
    """MCP expands bare-id read batches per position and reflects write_batch in root help."""

    class Public(Plugin):
        """Public items."""

        get_codes = ("pb",)

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            """Read a public item by id.

            Args:
                id: Public handle, e.g. "pb1".
            """
            return f"pub:{id}"

    d = Dispatch(skill_search="words")
    d.add("public", Public)
    server = d.server_with("mixed-get", options=MountOptions(write_batch="independent"))

    batch_res, help_res = results(
        server,
        ("get", {"id": ["pb1", "unknown99", "pb2"]}),
        ("get", {"path": "?"}),
    )
    items = batch_res.structuredContent["items"]
    assert [i["status"] for i in items] == ["read", "refused", "read"]
    assert items[0]["payload"] == "pub:pb1"
    assert items[2]["payload"] == "pub:pb2"
    help_text = help_res.content[0].text
    assert "stop at the first failure" not in help_text
    assert "Each runs on its own and all are answered together." in help_text


def test_absorbed_cancellation_and_deadline_never_start_subsequent_writes(dispatch):
    """Absorbing cancellation or exceeding deadline during item A stops B and C from starting."""
    # 1. Enclosing cancel scope cancelled during A while A absorbs cancel and returns receipt.
    started: list[str] = []
    outer_scope: list[anyio.CancelScope] = []

    async def cancel_run(bound: Bound) -> Outcome:
        t = bound.params["title"]
        started.append(t)
        if t == "A":
            outer_scope[0].cancel()
        return Outcome("committed", f"saved {t}", receipt=f"R-{t}")

    server = dispatch.server_with(
        "absorb-cancel",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, cancel_run),
        options=MountOptions(write_batch="independent"),
    )
    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]

    async def run_cancelled() -> None:
        with anyio.CancelScope() as scope:
            outer_scope.append(scope)
            await server.call_tool("create", {"calls": calls})

    anyio.run(run_cancelled)
    assert started == ["A"]

    # 2. Deadline expires during A while A absorbs cancel and returns its confirmed receipt.
    dl_started: list[str] = []

    async def absorb_deadline(bound: Bound) -> Outcome:
        t = bound.params["title"]
        dl_started.append(t)
        try:
            await anyio.sleep(0.08)
        except anyio.get_cancelled_exc_class():
            pass
        return Outcome("committed", f"saved {t}", receipt=f"R-{t}")

    dl_server = dispatch.server_with(
        "absorb-dl",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, absorb_deadline),
        options=MountOptions(write_batch="independent", deadline_s=0.03),
    )
    (dl_reply,) = results(dl_server, ("create", {"calls": calls}))
    assert dl_started == ["A"]
    assert dl_reply.structuredContent["items"][0]["receipt"] == "R-A"
    assert dl_reply.structuredContent["items"][1]["status"] == "unknown"
    assert dl_reply.structuredContent["items"][2]["status"] == "unstarted"


def test_deadline_preflight_arity_immutable_snapshot_and_receipt_guard(dispatch):
    """Preflight timeout keeps batch arity, snapshot freezes cut, and on_deadline never drops receipts."""
    import time

    from mcp.types import TextContent

    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]

    # 1. 3-write batch timing out during slow sync authorize keeps 3 items and failed/replay.
    def slow_auth(_b: Bound) -> None:
        time.sleep(0.05)

    s_auth = dispatch.server_with(
        "dl-auth",
        host=lambda _ctx: Host(
            lambda _t, _p: True,
            slow_auth,
            lambda _b: Outcome("committed", "x", receipt="R"),
        ),
        options=MountOptions(deadline_s=0.04),
    )
    (r_auth,) = results(s_auth, ("create", {"calls": calls}))
    items = r_auth.structuredContent["items"]
    assert len(items) == 3
    assert (items[0]["status"], items[0]["error"], items[0]["retry"]) == (
        "failed",
        "DeadlineExceeded",
        "replay",
    )
    assert items[1]["status"] == items[2]["status"] == "unstarted"

    # 2. 4-arg on_deadline returning CallToolResult that omits committed receipt is rejected.
    async def run_b_slow(bound: Bound) -> Outcome:
        t = bound.params["title"]
        if t == "B":
            await anyio.sleep(0.2)
        return Outcome("committed", f"saved {t}", receipt=f"R-{t}")

    def drop_receipt(n: str, a: Any, c: Any, partial: list[Outcome]) -> CallToolResult:
        assert partial[0].receipt == "R-A"
        return CallToolResult(
            content=[TextContent(type="text", text="dropped")], isError=False
        )

    s_drop = dispatch.server_with(
        "dl-drop",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, run_b_slow),
        options=MountOptions(deadline_s=0.04, on_deadline=drop_receipt),
    )
    (r_drop,) = results(s_drop, ("create", {"calls": calls}))
    assert r_drop.structuredContent["items"][0]["receipt"] == "R-A"

    # 3. Abandoned sync worker finishing mid-await inside on_deadline cannot shift cut from B to C.
    b_release = threading.Event()
    b_entered = threading.Event()

    def sync_b_slow(bound: Bound) -> Outcome:
        t = bound.params["title"]
        if t == "B":
            b_entered.set()
            b_release.wait(timeout=1.0)
        return Outcome("committed", f"saved {t}", receipt=f"R-{t}")

    async def slow_on_dl(n: str, a: Any, c: Any, partial: list[Outcome]) -> Outcome:
        b_release.set()
        await anyio.sleep(0.05)
        return Outcome(
            "unknown", "handoff-B", error="DeadlineExceeded", retry="reconcile"
        )

    s_snap = dispatch.server_with(
        "dl-snap",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, sync_b_slow),
        options=MountOptions(deadline_s=0.04, on_deadline=slow_on_dl),
    )
    (r_snap,) = results(s_snap, ("create", {"calls": calls}))
    assert b_entered.is_set()
    snap_items = r_snap.structuredContent["items"]
    assert snap_items[0]["receipt"] == "R-A"
    assert snap_items[1]["payload"] == "handoff-B"
    assert snap_items[2]["status"] == "unstarted"

    # 4. Failing on_deadline with an in-flight write (no prior commit) falls back cleanly.
    def boom_dl(n: str, a: Any, c: Any) -> Outcome:
        raise RuntimeError("on_deadline crashed")

    async def always_slow(_b: Bound) -> Outcome:
        await anyio.sleep(0.2)
        return Outcome("committed", "late", receipt="R")

    s_boom = dispatch.server_with(
        "dl-boom",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, always_slow),
        options=MountOptions(deadline_s=0.03, on_deadline=boom_dl),
    )
    (r_boom,) = results(s_boom, ("create", {"path": "shelf/add", "title": "A"}))
    assert r_boom.isError
    assert (
        r_boom.structuredContent["items"][0]["status"],
        r_boom.structuredContent["items"][0]["retry"],
    ) == ("unknown", "reconcile")

    # 5. Unrelated 4th optional param with default is not clobbered with outcomes.
    seen_note: list[Any] = []

    def optional_fourth(n: str, a: Any, c: Any, note: str = "keep") -> Outcome:
        seen_note.append(note)
        return Outcome(
            "unknown", f"note={note}", error="DeadlineExceeded", retry="reconcile"
        )

    s_opt = dispatch.server_with(
        "dl-opt",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, always_slow),
        options=MountOptions(deadline_s=0.03, on_deadline=optional_fourth),
    )
    (r_opt,) = results(s_opt, ("create", {"path": "shelf/add", "title": "A"}))
    assert seen_note == ["keep"]
    assert r_opt.structuredContent["items"][0]["payload"] == "note=keep"


def test_wire_serialization_handles_surrogate_blocks_non_iterable_content_and_deep_json(
    dispatch,
):
    """Native surrogate blocks, non-iterable content, and 260-deep payloads never lose receipts."""
    from dataclasses import dataclass

    from mcp.types import TextContent

    @dataclass(frozen=True)
    class ExtraOutcome(Outcome):
        content: Any = ()

    # 1. Native TextContent with lone surrogate.
    h1 = Host(
        lambda _t, _p: True,
        lambda _b: None,
        lambda _b: ExtraOutcome(
            "committed",
            "ok",
            receipt="R-1",
            content=(TextContent(type="text", text="bad\ud800"),),
        ),
    )
    (r1,) = results(
        dispatch.server_with("s1", host=lambda _c: h1),
        ("create", {"path": "shelf/add", "title": "A"}),
    )
    assert r1.structuredContent["items"][0]["receipt"] == "R-1"
    assert r1.model_dump_json()

    # 2. Non-iterable content attribute (int).
    h2 = Host(
        lambda _t, _p: True,
        lambda _b: None,
        lambda _b: ExtraOutcome("committed", "ok", receipt="R-2", content=5),
    )
    (r2,) = results(
        dispatch.server_with("s2", host=lambda _c: h2),
        ("create", {"path": "shelf/add", "title": "A"}),
    )
    assert r2.structuredContent["items"][0]["receipt"] == "R-2"
    assert r2.model_dump_json()

    # 3. 260-deep nested JSON payload triggers receipt-preserving fallback serialization.
    deep: Any = "leaf"
    for _ in range(260):
        deep = [deep]
    h3 = Host(
        lambda _t, _p: True,
        lambda _b: None,
        lambda _b: Outcome("committed", deep, receipt="R-DEEP"),
    )
    (r3,) = results(
        dispatch.server_with("s3", host=lambda _c: h3),
        ("create", {"path": "shelf/add", "title": "A"}),
    )
    assert r3.structuredContent["items"][0]["receipt"] == "R-DEEP"
    assert r3.structuredContent["items"][0]["status"] == "committed"
    assert r3.model_dump_json()


def test_capacity_limiter_has_no_leaks_and_holds_mixed_host_workers(dispatch):
    """CapacityLimiter never leaks on abandoned async handoff or pre-start cancel, and caps mixed hosts."""
    from mcp.types import CallToolRequestParams

    from mcp_dispatch.mcp_tools import _Mounted

    # 1. Leak path 1: sync factory returning async host when deadline fires during factory.
    release_fac = threading.Event()

    async def fast_async_run(_b: Bound) -> Outcome:
        return Outcome("read", "ok")

    def slow_sync_factory(_ctx: Any) -> Host:
        release_fac.wait(timeout=1.0)
        return Host(lambda _t, _p: True, lambda _b: None, fast_async_run)

    lim1 = anyio.CapacityLimiter(1)
    m1 = _Mounted(
        dispatch.registry,
        slow_sync_factory,
        MountOptions(max_concurrent_batches=1, deadline_s=0.04),
        lim1,
    )

    async def check_leak1() -> None:
        p = CallToolRequestParams(
            name="get", arguments={"path": "shelf/show", "book": "b1"}
        )
        r1 = await m1.call(p, None)
        assert r1.structuredContent["items"][0]["error"] == "DeadlineExceeded"
        release_fac.set()
        await anyio.sleep(0.05)
        assert lim1.borrowed_tokens == 0
        r2 = await m1.call(p, None)
        assert not r2.isError and lim1.borrowed_tokens == 0

    anyio.run(check_leak1)

    # 2. Leak path 2: cancellation before worker starts leaves borrowed_tokens == 0.
    lim2 = anyio.CapacityLimiter(1)
    m2 = _Mounted(
        dispatch.registry,
        lambda _ctx: Host(
            lambda _t, _p: True, lambda _b: None, lambda _b: Outcome("read", "ok")
        ),
        MountOptions(max_concurrent_batches=1),
        lim2,
    )

    async def check_leak2() -> None:
        p = CallToolRequestParams(
            name="get", arguments={"path": "shelf/show", "book": "b1"}
        )
        with anyio.CancelScope() as sc:
            sc.cancel()
            await m2.call(p, None)
        assert lim2.borrowed_tokens == 0

    anyio.run(check_leak2)

    # 3. Mixed host (async authorize + blocking sync run) holds limiter slot until worker exits.
    lock = threading.Lock()
    active = peak = 0
    started = threading.Event()
    release_run = threading.Event()

    async def async_auth(_b: Bound) -> None:
        return None

    def blocking_sync_run(_b: Bound) -> Outcome:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        started.set()
        release_run.wait(timeout=1.0)
        with lock:
            active -= 1
        return Outcome("read", "done")

    lim3 = anyio.CapacityLimiter(1)
    m3 = _Mounted(
        dispatch.registry,
        lambda _ctx: Host(lambda _t, _p: True, async_auth, blocking_sync_run),
        MountOptions(max_concurrent_batches=1, deadline_s=0.04),
        lim3,
    )

    async def check_mixed() -> None:
        p = CallToolRequestParams(
            name="get", arguments={"path": "shelf/show", "book": "b1"}
        )
        r1 = await m3.call(p, None)
        assert (
            started.is_set()
            and r1.structuredContent["items"][0]["error"] == "DeadlineExceeded"
        )
        r2 = await m3.call(p, None)
        assert r2.structuredContent["items"][0]["error"] == "DeadlineExceeded"
        release_run.set()
        await anyio.sleep(0.05)
        assert peak == 1 and lim3.borrowed_tokens == 0

    anyio.run(check_mixed)


def test_deadline_covers_mixed_sync_authorize_and_slow_wrap_call(dispatch):
    """Absolute deadline covers offloaded mixed sync authorize and slow wrap_call queuing."""
    import time

    committed: list[str] = []

    def slow_auth(_b: Bound) -> None:
        time.sleep(0.04)

    async def async_run(b: Bound) -> Outcome:
        committed.append(b.params["title"])
        return Outcome("committed", "saved", receipt="R")

    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]
    s_mix = dispatch.server_with(
        "mix-auth",
        host=lambda _ctx: Host(lambda _t, _p: True, slow_auth, async_run),
        options=MountOptions(deadline_s=0.045),
    )
    (r_mix,) = results(s_mix, ("create", {"calls": calls}))
    assert committed == []
    assert len(r_mix.structuredContent["items"]) == 3
    assert r_mix.structuredContent["items"][0]["error"] == "DeadlineExceeded"

    async def slow_wrap(name: str, args: Any, ctx: Any, call_next: Any) -> Any:
        await anyio.sleep(0.09)
        return await call_next()

    s_wrap = dispatch.server_with(
        "slow-wrap",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, async_run),
        options=MountOptions(deadline_s=0.04, wrap_call=slow_wrap),
    )
    (r_wrap,) = results(s_wrap, ("create", {"calls": calls}))
    assert committed == []
    assert len(r_wrap.structuredContent["items"]) == 3
    assert r_wrap.structuredContent["items"][0]["error"] == "DeadlineExceeded"


def test_falsy_wrap_call_is_still_invoked(dispatch):
    """A falsy callable wrap_call is honored rather than silently bypassed."""

    class FalsyWrap:
        def __bool__(self) -> bool:
            return False

        async def __call__(self, name: str, args: Any, ctx: Any, call_next: Any) -> Any:
            raise DispatchError("Forbidden", "blocked by wrapper")

    ran: list[str] = []

    def record_run(b: Bound) -> Outcome:
        ran.append(b.action.path)
        return Outcome("committed", "x", receipt="R")

    server = dispatch.server_with(
        "falsy-wrap",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, record_run),
        options=MountOptions(wrap_call=FalsyWrap()),
    )
    with pytest.raises(ExceptionGroup):
        results(server, ("create", {"path": "shelf/add", "title": "A"}))
    assert ran == []


def test_async_visible_works_with_lazy_skill_and_file_discovery_during_async_run(
    tmp_path,
):
    """Async visible() pre-warms Scope so async run() can invoke skill/list and skill/get."""
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    (skills_dir / "guide.md").write_text(
        "---\ntitle: Demo guide\nsummary: Helpful guide\nanswers:\n  - how do I demo?\n---\nUse it.\n",
        encoding="utf-8",
    )

    class WithSkill(Plugin):
        """Plugin with one skill."""

        @classmethod
        def skills_dir(cls):
            return skills_dir

        @action(GET)
        def show(self, call: Any) -> str:
            """Show demo."""
            return "ok"

    d = Dispatch(skill_search="words")
    d.add("demo", WithSkill)

    async def vis(_t: str, _p: str) -> bool:
        await anyio.sleep(0)
        return True

    async def run(b: Bound) -> Outcome:
        try:
            return Outcome("read", b.invoke(None))
        except DispatchError as exc:
            return Outcome("refused", exc.render(), error=exc.code)

    server = d.server_with(
        "async-skill", host=lambda _ctx: Host(vis, lambda _b: None, run)
    )
    listed_res, got_res = results(
        server,
        ("get", {"path": "skill/list"}),
        ("get", {"path": "skill/get", "name": "guide"}),
    )
    assert not listed_res.isError and "guide" in listed_res.content[0].text
    assert not got_res.isError and "Use it." in got_res.content[0].text


def test_register_rejects_options_combined_with_legacy_kwargs(dispatch):
    """Passing options alongside legacy example_path or open_world raises TypeError."""
    from mcp_dispatch import mcp_tools

    with pytest.raises(TypeError, match="not both"):
        mcp_tools.register(
            FastMCP("conflict"),
            dispatch.registry,
            lambda _ctx: local_host(lambda: nullcontext(None)),
            options=MountOptions(),
            example_path="shelf/show",
        )


def test_host_owned_skill_package_preserves_custom_search_description():
    """Custom search descriptions stay intact with builtin_skills=False and host-owned skills."""
    from mcp_dispatch import searches

    custom = 'Search one kind or several. `t` narrows, e.g. {"q": "tag", "t": "skill"}.'

    class CustomSkill(Plugin):
        """Host-owned skills."""

        @action(GET)
        def get(self, call: Any, *, name: str) -> str:
            """Read a skill.

            Args:
                name: Skill name, e.g. "demo".
            """
            return f"skill:{name}"

        @searches(("skill",))
        def find(self, call: Any, *, q: str) -> str:
            """Find skills.

            Args:
                q: Search text, e.g. "demo".
            """
            return f"found:{q}"

    d = Dispatch(search=custom, builtin_skills=False, skill_search="words")
    d.add("skill", CustomSkill)

    # Visible host-owned skill package preserves custom search description and schema.
    server = d.server_with("custom-skill")
    search_tool = next(t for t in listed(server) if t.name == "search")
    assert search_tool.description == custom
    assert "skill" in search_tool.inputSchema["properties"]["t"]["description"]

    # Hiding skill/search still scrubs the skill suggestion.
    hidden = d.server_with(
        "hidden-skill",
        host=lambda _ctx: Host(
            lambda t, p: p != "skill/search",
            lambda _b: None,
            lambda _b: Outcome("read", "ok"),
        ),
    )
    hidden_search = next(t for t in listed(hidden) if t.name == "search")
    assert "skill" not in str(hidden_search.description)
    assert "skill" not in hidden_search.inputSchema["properties"]["t"]["description"]

    # Even without a skill package, a host-authored custom description is not wiped.
    d_only = Dispatch(search=custom, builtin_skills=False, skill_search="words")
    only_search = next(
        t for t in listed(d_only.server_with("only")) if t.name == "search"
    )
    assert only_search.description == custom


@pytest.mark.parametrize("deadline_s", [None, 5.0])
def test_external_asyncio_task_cancel_propagates_and_stops_later_writes(
    dispatch, deadline_s
):
    """External asyncio.Task.cancel() propagates CancelledError and halts later writes."""
    import asyncio

    started: list[str] = []
    entered_b = asyncio.Event()

    async def run(bound: Bound) -> Outcome:
        title = bound.params["title"]
        started.append(title)
        if title == "B":
            entered_b.set()
            await asyncio.sleep(10)
        return Outcome("committed", f"saved {title}", receipt=f"R-{title}")

    opts = MountOptions(write_batch="independent", deadline_s=deadline_s)
    server = dispatch.server_with(
        "ext-cancel",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, run),
        options=opts,
    )
    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]

    async def exercise() -> bool:
        task = asyncio.create_task(server.call_tool("create", {"calls": calls}))
        await entered_b.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return task.cancelled()

    assert asyncio.run(exercise()) is True
    assert started == ["A", "B"]


def test_external_cancel_stops_sync_host_and_absorbed_async_host_writes(dispatch):
    """External asyncio.Task.cancel() stops later writes on sync hosts and absorbed async hosts."""
    import asyncio

    # 1. Sync host (no deadline): external task.cancel() stops B and C from starting.
    sync_started: list[str] = []
    entered_a = threading.Event()
    release_a = threading.Event()

    def sync_run(bound: Bound) -> Outcome:
        t = bound.params["title"]
        sync_started.append(t)
        if t == "A":
            entered_a.set()
            release_a.wait(timeout=1.0)
        return Outcome("committed", f"saved {t}", receipt=f"R-{t}")

    sync_server = dispatch.server_with(
        "ext-sync-cancel",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, sync_run),
        options=MountOptions(write_batch="independent"),
    )
    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]

    async def cancel_sync() -> bool:
        task = asyncio.create_task(sync_server.call_tool("create", {"calls": calls}))
        while not entered_a.is_set():
            await asyncio.sleep(0.005)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release_a.set()
        await asyncio.sleep(0.03)
        return task.cancelled()

    assert asyncio.run(cancel_sync()) is True
    assert sync_started == ["A"]

    # 2. Async host where A absorbs CancelledError and returns a receipt: B and C never start.
    async_started: list[str] = []
    in_a = asyncio.Event()

    async def absorb_run(bound: Bound) -> Outcome:
        t = bound.params["title"]
        async_started.append(t)
        if t == "A":
            in_a.set()
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                return Outcome("committed", "saved A", receipt="R-A")
        return Outcome("committed", f"saved {t}", receipt=f"R-{t}")

    async_server = dispatch.server_with(
        "ext-absorb-cancel",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, absorb_run),
        options=MountOptions(write_batch="independent"),
    )

    async def cancel_absorbed() -> bool:
        task = asyncio.create_task(async_server.call_tool("create", {"calls": calls}))
        await in_a.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        return task.cancelled()

    assert asyncio.run(cancel_absorbed()) is True
    assert async_started == ["A"]


def test_depth_200_payload_triggers_per_item_fallback_preserving_healthy_siblings(
    dispatch,
):
    """Depth > 128 payloads fall back per item so JSONRPCResponse succeeds and healthy siblings stay intact."""
    from mcp.types import JSONRPCResponse

    deep: Any = "leaf"
    for _ in range(210):
        deep = [deep]

    def run(bound: Bound) -> Outcome:
        if bound.params["title"] == "Deep":
            return Outcome("committed", deep, receipt="R-DEEP")
        return Outcome("committed", "healthy saved", receipt="R-OK")

    server = dispatch.server_with(
        "depth-fallback",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, run),
    )
    (reply,) = results(
        server,
        (
            "create",
            {
                "calls": [
                    {"path": "shelf/add", "title": "Good"},
                    {"path": "shelf/add", "title": "Deep"},
                ]
            },
        ),
    )
    env = JSONRPCResponse(
        jsonrpc="2.0",
        id=1,
        result=reply.model_dump(by_alias=True, exclude_none=True),
    )
    assert env.model_dump_json()
    first, second = reply.structuredContent["items"]
    assert (first["status"], first["receipt"], first["payload"]) == (
        "committed",
        "R-OK",
        "healthy saved",
    )
    assert (second["status"], second["receipt"], second["payload"]) == (
        "committed",
        "R-DEEP",
        "[payload unavailable as JSON]",
    )


def test_lease_rejects_late_worker_after_close():
    """A late queued worker entering _Lease.run_worker after close() is rejected before running."""
    from concurrent.futures import CancelledError

    from mcp_dispatch.mcp_tools import _Lease

    ran: list[str] = []

    async def exercise() -> None:
        lim = anyio.CapacityLimiter(1)
        lease = _Lease(lim)
        await lease.acquire()
        lease.close()
        assert lim.borrowed_tokens == 0
        with pytest.raises(CancelledError):
            lease.run_worker(lambda: ran.append("bad"))
        assert lim.borrowed_tokens == 0

    anyio.run(exercise)
    assert ran == []


def test_wrap_call_mutating_result_cannot_corrupt_saved_receipt_fallback(dispatch):
    """Mutating a returned CallToolResult inside wrap_call cannot corrupt the saved receipt fallback."""

    async def mutating_wrap(name: str, args: Any, ctx: Any, call_next: Any) -> Any:
        res = await call_next()
        res.content.clear()
        res.structuredContent.clear()
        raise RuntimeError("post-commit wrapper failure")

    server = dispatch.server_with(
        "mutate-wrap",
        host=lambda _ctx: Host(
            lambda _t, _p: True,
            lambda _b: None,
            lambda _b: Outcome("committed", "saved", receipt="R-SAFE"),
        ),
        options=MountOptions(wrap_call=mutating_wrap),
    )
    (reply,) = results(server, ("create", {"path": "shelf/add", "title": "A"}))
    assert not reply.isError
    assert reply.structuredContent["items"][0]["receipt"] == "R-SAFE"
    assert reply.content and "saved" in reply.content[0].text


def test_expected_count_handles_mixed_bare_ids_and_explicit_list_id_actions(dispatch):
    """_expected_count expands bare-id batches structurally without miscounting explicit id lists."""
    from mcp.types import CallToolRequestParams

    from mcp_dispatch.mcp_tools import _expected_count

    mixed = CallToolRequestParams(
        name="get", arguments={"calls": [{"id": ["u1", "u2"]}, {"path": "?"}]}
    )
    explicit = CallToolRequestParams(
        name="get", arguments={"path": "shelf/show", "id": ["u1", "u2"]}
    )
    assert _expected_count(dispatch.registry, mixed) == 3
    assert _expected_count(dispatch.registry, explicit) == 1


def test_positional_only_on_deadline_outcomes_parameter_receives_partial(dispatch):
    """Positional-only 4th `outcomes` parameter on on_deadline receives partial outcomes cleanly."""
    seen: list[list[Outcome]] = []

    def pos_only(name: str, args: Any, ctx: Any, outcomes: list[Outcome], /) -> Outcome:
        seen.append(list(outcomes))
        return Outcome(
            "unknown", "pos-only-handoff", error="DeadlineExceeded", retry="reconcile"
        )

    async def run(bound: Bound) -> Outcome:
        if bound.params["title"] == "B":
            await anyio.sleep(0.2)
        return Outcome(
            "committed",
            f"saved {bound.params['title']}",
            receipt=f"R-{bound.params['title']}",
        )

    server = dispatch.server_with(
        "pos-only-dl",
        host=lambda _ctx: Host(lambda _t, _p: True, lambda _b: None, run),
        options=MountOptions(deadline_s=0.04, on_deadline=pos_only),
    )
    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]
    (reply,) = results(server, ("create", {"calls": calls}))
    assert len(seen) == 1 and seen[0][0].receipt == "R-A"
    assert reply.structuredContent["items"][0]["receipt"] == "R-A"
    assert reply.structuredContent["items"][1]["payload"] == "pos-only-handoff"


def test_async_visible_works_with_package_file_get_and_find_package_files(tmp_path):
    """Async visible() pre-warms package files so async run() handles package-file/get cleanly."""
    from mcp_dispatch import PackageFiles, package_file_plugin

    files_dir = tmp_path / "files"
    files_dir.mkdir()
    (files_dir / "notes.md").write_text(
        "# Notes\nImportant content.\n", encoding="utf-8"
    )

    class WithFiles(Plugin):
        """Plugin with package files."""

        package_files = PackageFiles(files_dir)

        @action(GET)
        def show(self, call: Any) -> str:
            """Show demo."""
            return "ok"

    d = Dispatch(skill_search="words")
    d.add("demo", WithFiles)
    d.add("package-file", package_file_plugin(GET))

    async def vis(_t: str, _p: str) -> bool:
        await anyio.sleep(0)
        return True

    async def run(b: Bound) -> Outcome:
        try:
            return Outcome("read", b.invoke(None))
        except DispatchError as exc:
            return Outcome("refused", exc.render(), error=exc.code)

    server = d.server_with(
        "async-files", host=lambda _ctx: Host(vis, lambda _b: None, run)
    )
    listed_f, got, missing, guide = results(
        server,
        ("get", {"path": "package-file/get"}),
        ("get", {"path": "package-file/get", "id": "demo/notes.md"}),
        ("get", {"path": "package-file/get", "id": "demo/missing.md"}),
        ("get", {"path": "skill/get", "name": "find-package-files"}),
    )
    assert not listed_f.isError and "demo/notes.md" in listed_f.content[0].text
    assert not got.isError and "Important content." in got.content[0].text
    assert (
        missing.isError and missing.structuredContent["items"][0]["error"] == "NotFound"
    )
    assert not guide.isError and "package-file/get" in guide.content[0].text


def test_wrap_call_retry_loop_blocking_deadline_and_no_duplicate_repair_note(dispatch):
    """Retrying wrap_call resets progress, expired loop-blocking run triggers deadline, repairs note once."""
    import time

    # 1. N3: Retrying wrap_call does not duplicate items in progress.
    attempts = 0

    async def retry_wrap(name: str, args: Any, ctx: Any, call_next: Any) -> Any:
        nonlocal attempts
        attempts += 1
        first = await call_next()
        if attempts == 1:
            return await call_next()
        return first

    s_retry = dispatch.server_with(
        "retry-wrap",
        host=lambda _ctx: Host(
            lambda _t, _p: True, lambda _b: None, lambda _b: Outcome("read", "ok")
        ),
        options=MountOptions(wrap_call=retry_wrap),
    )
    (r_retry,) = results(s_retry, ("get", {"path": "shelf/show", "book": "b1"}))
    assert len(r_retry.structuredContent["items"]) == 1

    # 2. N5: Loop-blocking async run that overruns deadline_s still triggers on_deadline.
    dl_called: list[str] = []

    async def blocking_async_run(bound: Bound) -> Outcome:
        time.sleep(0.05)
        return Outcome(
            "committed",
            f"saved {bound.params['title']}",
            receipt=f"R-{bound.params['title']}",
        )

    def on_dl(n: str, a: Any, c: Any, partial: list[Outcome]) -> Outcome:
        dl_called.append(n)
        return Outcome(
            "unknown", "loop-overrun", error="DeadlineExceeded", retry="reconcile"
        )

    s_block = dispatch.server_with(
        "loop-block",
        host=lambda _ctx: Host(
            lambda _t, _p: True, lambda _b: None, blocking_async_run
        ),
        options=MountOptions(deadline_s=0.03, on_deadline=on_dl),
    )
    calls = [{"path": "shelf/add", "title": t} for t in ("A", "B", "C")]
    (r_block,) = results(s_block, ("create", {"calls": calls}))
    assert dl_called == ["create"]
    assert r_block.structuredContent["items"][0]["receipt"] == "R-A"
    assert r_block.structuredContent["items"][1]["payload"] == "loop-overrun"
    assert r_block.structuredContent["items"][2]["status"] == "unstarted"

    # 3. N7: Post-commit repair note is never prepended twice on wrap_call timeout.
    async def post_slow_wrap(name: str, args: Any, ctx: Any, call_next: Any) -> Any:
        res = await call_next()
        await anyio.sleep(0.1)
        return res

    s_rep = dispatch.server_with(
        "repair-once",
        host=lambda _ctx: Host(
            lambda _t, _p: True,
            lambda _b: None,
            lambda _b: Outcome("committed", "ok", receipt="R-1"),
        ),
        options=MountOptions(deadline_s=0.05, wrap_call=post_slow_wrap),
    )
    (r_rep,) = results(
        s_rep, ("create", {"calls": "[{path: 'shelf/add', title: 'A'}]"})
    )
    payload = r_rep.structuredContent["items"][0]["payload"]
    assert payload.count("note: JSON sent as text was repaired:") == 1
