"""The tools over MCP, as a client lists and calls them: a real server and the
in-memory client of the SDK."""

from __future__ import annotations

import json
import threading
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
    Plugin,
    Tool,
    action,
    mcp_tools,
    searches,
)
from mcp_dispatch.tags import SEARCH_DESCRIPTION, STANDARD_DESCRIPTIONS

CALLS: list[tuple[str, Any]] = []
SEVERAL = (
    "for several {what} at once: a list of up to 20 calls, each an object with its"
    " own {keys}. Each runs on its own; all are answered together."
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
    assert not result.isError and result.structuredContent is None
    (content,) = result.content
    assert content.type == "text"
    return content.text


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
    schemas = {tool.name: tool.inputSchema for tool in listed(dispatch.server("b"))}
    for name in ("get", "create", "destroy", "share"):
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
                    + SEVERAL.format(what="calls", keys="`path` and arguments"),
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
        'hint: search(q); the path "search?" explains them'
    )


def test_the_search_for_the_how_to_guides_is_answered_where_none_is_installed(
    dispatch,
):
    # the search an initial message names, on a host whose plugins ship no skill
    dispatch.add_initial_message(SKILL_SEARCH)
    server = dispatch.server("bookshelf")
    none = "No skills are installed here."
    assert call(server, "search", q="lend a book", t="skill") == none
    # also where a package takes any kind, and as one of several searches
    dispatch.add("films", Films)
    server = dispatch.server("bookshelf")
    assert call(server, "search", q="lend a book", t="skill") == none
    assert call(server, "search", calls=[{"q": "lend a book", "t": "skill"}]) == (
        f"1 call: 1 ok.\n\n[1] search\n{none}"
    )
    # without `t` the skills take no part where there is none
    assert call(server, "search", q="dune") == (
        "[films]\nfilms for dune\n\n[shelf]\nbooks for dune"
    )


def test_a_path_on_the_search_tool_is_refused_unless_it_asks_for_help(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "search", path="search", q="dune", t="book") == (
        "[error:BadInput] the `search` tool takes no path\n"
        'hint: nothing was done; send search {"q": "dune", "t": "book"}'
    )
    assert call(server, "search", path="shelf") == (
        "[error:BadInput] the `search` tool takes no path\n"
        'hint: nothing was done; send search {"q": "<words>"}'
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


def test_several_calls_in_one_are_answered_together_under_their_paths(dispatch):
    server = dispatch.server("bookshelf", call=lambda ctx: "mira")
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
        "6 calls, each on its own: 3 ok, 3 failed (2, 3, 5). A failed call did not"
        " stop or undo the others.\n\n"
        "[1] shelf/show\nb1: Dune\n\n"
        "[2] shelf/show\n[error:NotFound] no book has the id 'b99'\n"
        'hint: get {"path": "shelf/list"} lists the books\n\n'
        "[3] shelf/add\n[error:BadInput] shelf/add goes through the `create` tool,"
        " not `get`\nhint: nothing was done; send the same call with `create`\n\n"
        "[4] shelf/show/book?\nshelf/show/book (string; required): The book's id,"
        ' e.g. "b1".\n\n'
        '[5] (no path)\n[error:BadInput] a call needs a "path":'
        ' "<package>/<action>"\nhint: the path "?" lists what is installed\n\n'
        "[6] shelf/show\nb2: Dune"
    )
    # each one that was run got its own call context, in the order sent
    assert CALLS == [("show", "mira")] * 3


def test_a_list_of_one_call_is_answered_as_one_call(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", calls=[{"path": "shelf/show", "book": "b1"}]) == (
        "1 call: 1 ok.\n\n[1] shelf/show\nb1: Dune"
    )
    assert call(server, "search", calls=[{"q": "dune"}]) == (
        "1 call: 1 ok.\n\n[1] search\nbooks for dune"
    )


def test_several_searches_in_one_are_answered_together_as_searches(dispatch):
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
        "4 calls, each on its own: 3 ok, 1 failed (3). A failed call did not stop"
        " or undo the others.\n\n"
        "[1] search\nbooks for dune\n\n"
        "[2] search\nbooks for herbert\n\n"
        "[3] search\n[error:NotFound] nothing installed here finds the kind 'film'\n"
        "hint: kinds: book\n\n"
        "[4] search/q?\nsearch/q for shelf (string; required): A word of the title,"
        ' e.g. "dune".'
    )


def test_a_list_of_calls_that_is_not_one_is_refused_whole_and_runs_nothing(dispatch):
    server = dispatch.server("bookshelf")
    one = {"path": "shelf/show", "book": "b1"}
    form = 'hint: {"calls": [{"path": "<package>/<action>", ...}, ...]}'
    assert call(server, "get", calls=[one], path="shelf/show") == (
        '[error:BadInput] "calls" stands alone: each call inside it has its own'
        f' "path" and arguments\n{form}'
    )
    assert call(server, "get", calls=[]) == (
        f'[error:BadInput] "calls" is a list of one or more calls\n{form}'
    )
    assert call(server, "get", calls=[one] * 21) == (
        "[error:BadInput] 21 calls in one; the limit is 20\n"
        "hint: nothing was done; send them in smaller lists"
    )
    assert call(server, "get", calls=[{"calls": [one]}]).endswith(
        '[1] (no path)\n[error:BadInput] a call inside "calls" is one call: it'
        ' cannot hold "calls" itself'
    )
    assert CALLS == []


def test_a_list_of_searches_that_is_not_one_is_refused_in_the_form_of_a_search(
    dispatch,
):
    server = dispatch.server("bookshelf")
    form = 'hint: {"calls": [{"q": "<words>", ...}, ...]}'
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
        "hint: nothing was done; send the same call with `create`"
    )
    assert call(server, "create", path="shelf/remove", book="b1") == (
        "[error:BadInput] shelf/remove goes through the `destroy` tool, not"
        " `create`\nhint: nothing was done; send the same call with `destroy`"
    )
    assert call(server, "search", path="shelf/show", book="b1") == (
        "[error:BadInput] shelf/show goes through the `get` tool, not `search`\n"
        "hint: nothing was done; send the same call with `get`"
    )
    assert CALLS == []


def test_the_search_as_a_path_of_another_tool_is_refused_and_names_the_call(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", path="search", q="dune", t="book") == (
        "[error:BadInput] the search is a tool of its own, `search`, not a path of"
        ' `get`\nhint: nothing was done; send search {"q": "dune", "t": "book"}'
    )
    assert call(server, "get", path="search") == (
        "[error:BadInput] the search is a tool of its own, `search`, not a path of"
        " `get`\nhint: nothing was done; send search {}"
    )
    assert CALLS == []


def test_what_a_call_gets_wrong_is_said_from_the_signature(dispatch):
    server = dispatch.server("bookshelf")
    assert call(server, "get", path="shelf/show", colour="red") == (
        "[error:BadInput] shelf/show: unknown argument `colour`; `book` is missing\n"
        'hint: shelf/show(book); the path "shelf/show?" explains them'
    )
    assert call(server, "get", path="shelf/lend", book="b1") == (
        "[error:NotFound] shelf has no action 'lend'\n"
        'hint: the path "shelf/?" lists its actions'
    )
    assert call(server, "get", path="attic/show") == (
        "[error:NotFound] no package 'attic' is installed here\nhint: installed: shelf"
    )
    for arguments in ({}, {"book": "b1"}, {"path": 5}, {"path": "shelf"}):
        assert call(server, "get", **arguments).startswith("[error:BadInput] a ")
    assert CALLS == []


def test_an_action_that_refuses_a_call_is_answered_with_its_code_and_its_hint(
    dispatch,
):
    assert call(dispatch.server("bookshelf"), "get", path="shelf/show", book="b99") == (
        "[error:NotFound] no book has the id 'b99'\n"
        'hint: get {"path": "shelf/list"} lists the books'
    )


def test_an_action_that_fails_is_answered_without_its_details_and_logged(
    dispatch, caplog
):
    answer = call(dispatch.server("bookshelf"), "get", path="shelf/show", book="b13")
    assert answer == (
        "[error:Internal] something went wrong on the server\nhint: try again later"
    )
    assert "fell over" not in answer and "books.db" not in answer
    (record,) = [one for one in caplog.records if one.name == "mcp_dispatch"]
    assert record.getMessage() == "shelf/show failed"
    assert record.levelname == "ERROR"
    assert "the shelf fell over: /var/lib/books.db is locked" in caplog.text


def test_an_action_that_returns_no_text_is_answered_as_a_failure(dispatch, caplog):
    class Odd(Plugin):
        """Odd."""

        @action(GET)
        def go(self, call: Any) -> str:
            """Go."""
            return ["not", "text"]  # type: ignore[return-value]

    dispatch.add("odd", Odd)
    assert call(dispatch.server("bookshelf"), "get", path="odd/go") == (
        "[error:Internal] something went wrong on the server\nhint: try again later"
    )
    assert "odd/go returned list" in caplog.text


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
        ' string)\nhint: shelf/add(title, tags=null); the path "shelf/add?" explains'
        " them"
    )


def test_a_list_of_calls_sent_as_text_is_repaired_and_the_answer_says_so(dispatch):
    server = dispatch.server("bookshelf")
    report = (
        "2 calls, each on its own: 2 ok.\n\n"
        "[1] shelf/add\nadded Dune\n\n[2] shelf/add\nadded Emma"
    )
    assert call(
        server,
        "create",
        calls='[{path: "shelf/add", title: Dune}, {"path": "shelf/add", "title": "Emma"}',
    ) == (
        'note: JSON sent as text was repaired: "calls" (unquoted key `path`,'
        " unquoted key `title`, unquoted text `Dune`, missing closing `]`). Check"
        f" that the call below did what you meant.\n{report}"
    )
    assert call(
        server,
        "create",
        calls=[
            {"path": "shelf/add", "title": "Dune"},
            "{'path': 'shelf/add', 'title': 'Emma'}",
        ],
    ) == (
        "note: JSON sent as text was repaired: call 2 (single quotes). Check that"
        f" the call below did what you meant.\n{report}"
    )
    # what is JSON already is read as it is and nothing is noted
    as_text = '[{"path": "shelf/add", "title": "Dune"}, {"path": "shelf/add", "title": "Emma"}]'
    assert call(server, "create", calls=as_text) == report
    assert call(server, "create", calls='[{"path": "shelf/add" "title": "Dune"}]') == (
        '[error:BadInput] "calls" is not JSON: `,` or `}` is expected at character 23'
        '\nhint: {"calls": [{"path": "<package>/<action>", ...}, ...]}'
    )


def test_a_call_sent_as_text_that_is_repaired_and_then_refused_counts_as_failed(
    dispatch,
):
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
        "1 call: 0 ok, 1 failed (1).\n\n"
        "[1] shelf/add\n[error:BadInput] shelf/add: unknown argument `colour`\n"
        'hint: shelf/add(title, tags=null); the path "shelf/add?" explains them'
    )
    assert CALLS == []


def test_an_argument_that_is_repaired_for_a_call_its_action_refuses_counts_as_failed(
    dispatch,
):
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
        "3 calls, each on its own: 2 ok, 1 failed (1). A failed call did not stop"
        " or undo the others.\n\n"
        f"[1] lists/add\n{refusal}\n\n"
        f"[2] lists/add\n{note.format(id='b2')}a list of 2\n\n"
        "[3] lists/add\na list of 1"
    )
    # sent as the one call of a list, it is one failed call
    assert (
        call(server, "create", calls=[{"path": "lists/add", "books": "['b1', b99]"}])
        == f"1 call: 0 ok, 1 failed (1).\n\n[1] lists/add\n{refusal}"
    )


# --- what an action gets as `call` ----------------------------------------------


def test_without_a_factory_an_action_gets_none_as_its_call(dispatch):
    call(dispatch.server("bookshelf"), "get", path="shelf/show", book="b1")
    assert CALLS == [("show", None)]


def test_an_action_gets_what_the_hosts_factory_makes_of_the_context(dispatch):
    seen: list[Any] = []

    def make(ctx: Any) -> dict[str, Any]:
        seen.append(ctx)
        return {"who": "mira", "request": ctx.request_id}

    server = dispatch.server("bookshelf", call=make)
    results(
        server,
        ("get", {"path": "shelf/show", "book": "b1"}),
        ("search", {"q": "dune"}),
        # neither help nor a refused call is a call: the factory is not asked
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
    def refuse(ctx: Any) -> Any:
        raise DispatchError("Forbidden", "sign in first")

    def fail(ctx: Any) -> Any:
        raise KeyError("no session for token t0p-s3cret")

    server = dispatch.server("bookshelf", call=refuse)
    assert call(server, "get", path="shelf/show", book="b1") == (
        "[error:Forbidden] sign in first"
    )
    server = dispatch.server("bookshelf", call=fail)
    answer = call(server, "get", path="shelf/show", book="b1")
    assert answer == (
        "[error:Internal] something went wrong on the server\nhint: try again later"
    )
    assert "t0p-s3cret" in caplog.text and CALLS == []


def test_each_call_runs_in_a_worker_thread(dispatch):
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
    assert call(dispatch.server("b", call=make), "get", path="clock/thread") == "ran"
    assert len(threads) == 2 and threads[0] == threads[1] != threading.get_ident()


def test_the_reference_plugin_serves_its_host_over_mcp(stock, store):
    dispatch = Dispatch(skill_search="words")
    dispatch.add("stock", stock)
    server = dispatch.server("labkit", call=lambda ctx: store)
    gloves = {"item": "nitrile gloves M", "count": 12, "unit": "boxes"}
    answers = [
        result.content[0].text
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
        'hint: search {"q": "gloves", "t": "item"} finds items by a word',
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
        "hint: nothing was done; send the same call with `write`"
    )
    assert "Tools: `write` (writes), `read` (reads)." in call(server, "read", path="?")
    assert call(server, "read", path="skill/list") == "No skills are installed here."
    # a standard tool this host does not have is no tool of its server
    (result,) = results(server, ("get", {"path": "notes/show", "note": "n1"}))
    assert result.isError and result.content[0].text == "Unknown tool: get"


def test_a_host_mounts_the_tools_on_its_own_server_and_runs_each_call_itself(
    dispatch,
):
    seen: list[tuple[Any, ...]] = []

    async def run(ctx: Any, bound: Bound) -> str:
        seen.append(
            (bound.tool.name, bound.tool.writes, bound.action.path, bound.params)
        )
        assert isinstance(ctx, Context)
        return "host: " + bound.run({"transaction": bound.tool.writes})

    dispatch.add("films", Films)
    dispatch.add_initial_message("You keep the lab's bookshelf.")
    server = FastMCP("own", instructions=dispatch.initial_message)

    @server.tool()
    def ping() -> str:
        """Answer."""
        return "pong"

    assert dispatch.mount(server, run) is None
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
        ("create", True, "shelf/add", {"title": "Emma", "tags": ["a"]}),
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
    async def run(ctx: Any, bound: Bound) -> str:
        try:
            return bound.run(None)
        except DispatchError as exc:
            return exc.render()

    server = FastMCP("own")
    dispatch.mount(server, run, example_path="shelf/show", open_world=True)
    assert call(server, "get", path="shelf/show", book="b99").startswith(
        "[error:NotFound] no book has the id 'b99'\nhint: "
    )
    (get, *_) = listed(server)
    assert '"shelf/show"' in get.inputSchema["properties"]["path"]["description"]
    assert get.annotations.openWorldHint is True
    # what the host's `run` does not catch is the server's to report
    (result,) = results(server, ("get", {"path": "shelf/show", "book": "b13"}))
    assert result.isError and "the shelf fell over" in result.content[0].text


def test_a_refusal_that_a_mounted_hosts_run_lets_through_reads_like_every_other(
    dispatch,
):
    rolled_back: list[str] = []

    async def run(ctx: Any, bound: Bound) -> str:
        try:  # as a host does whose transaction rolls back on any exception
            return bound.run(None)
        except DispatchError:
            rolled_back.append(bound.action.path)
            raise

    server = FastMCP("own")
    dispatch.mount(server, run)
    (result,) = results(server, ("get", {"path": "shelf/show", "book": "b99"}))
    assert not result.isError
    assert result.content[0].text.startswith(
        "[error:NotFound] no book has the id 'b99'\nhint: "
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
    assert said.startswith(
        "2 calls, each on its own: 1 ok, 1 failed (1). A failed call did not stop"
        " or undo the others.\n\n[1] shelf/show\n[error:NotFound] "
    )
