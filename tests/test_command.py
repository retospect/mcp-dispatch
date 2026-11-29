"""A call made without a client: from the words of a command line, with the
same tools, paths and arguments as over MCP."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    Bound,
    DispatchError,
    Plugin,
    Registry,
    action,
    cli,
    command,
    searches,
)

FORM = (
    "hint: a call is written <tool> [<path>] [<key>=<value> ...], e.g. create"
    " shelf/add title=Dune, or with its JSON as an example shows it: create"
    """ '{"path": "shelf/add", "title": "Dune"}'"""
)


class Shelf(Plugin):
    """Books on a shelf."""

    @action(CREATE)
    def add(
        self,
        call: Any,
        *,
        title: str,
        copies: int = 1,
        used: bool = False,
        tags: list[str] | None = None,
    ) -> str:
        """Put a book on the shelf.

        Args:
            title: The book's title, e.g. "Dune".
            copies: How many, e.g. 2.
            used: Whether it is used.
            tags: Labels, e.g. ["sf"].

        Returns:
            What was added.

        Example:
            create {"path": "shelf/add", "title": "Dune"}
        """
        if title == "Necronomicon":
            raise DispatchError("Forbidden", "that book stays off the shelf")
        if call is not None:
            call.append(title)
        return f"{title!r} x{copies} used={used} tags={tags} call={call!r}"

    @action(GET)
    def show(self, call: Any, *, book: str) -> str:
        """Show a book.

        Args:
            book: The book's id, e.g. "b1".

        Returns:
            The book.

        Example:
            get {"path": "shelf/show", "book": "b1"}
        """
        return f"book {book}"

    @searches(kinds=["book"])
    def find(self, call: Any, *, q: str) -> str:
        """Find books.

        Args:
            q: Words, e.g. "dune".

        Returns:
            The books.

        Example:
            search {"q": "dune", "t": "book"}
        """
        return f"books for {q}"


@pytest.fixture
def registry() -> Registry:
    found = Registry()
    found.register("shelf", Shelf)
    return found


# --- the words of a command line ------------------------------------------------


def test_the_words_are_a_path_and_arguments_each_as_its_text():
    assert command.arguments(["shelf/add", "title=Dune", "copies=2"]) == {
        "path": "shelf/add",
        "title": "Dune",
        "copies": "2",
    }
    # a search has no path; a value may hold `=` and may be empty
    assert command.arguments(["q=a=b", "t="]) == {"q": "a=b", "t": ""}
    assert command.arguments([]) == {}
    assert command.arguments(["?"]) == {"path": "?"}


def test_the_words_may_be_the_json_of_the_call_as_an_example_writes_it():
    assert command.arguments(['{"path": "shelf/add", "copies": 2}']) == {
        "path": "shelf/add",
        "copies": 2,
    }
    assert command.arguments([' {"calls": [{"q": "dune"}]}']) == {
        "calls": [{"q": "dune"}]
    }


@pytest.mark.parametrize(
    ("words", "said"),
    [
        (["shelf/add", "Dune"], "'Dune' is not <key>=<value>"),
        (["shelf/add", "=Dune"], "'=Dune' is not <key>=<value>"),
        (["title=Dune", "title=Emma"], "`title` is given twice"),
        (["shelf/add", "path=shelf/show"], "`path` is given twice"),
    ],
)
def test_words_that_are_no_call_are_refused_with_the_form(words, said):
    with pytest.raises(DispatchError) as caught:
        command.arguments(words)
    assert caught.value.render() == f"[error:BadInput] {said}\n{FORM}"


def test_json_that_cannot_be_read_is_refused_with_the_form():
    with pytest.raises(DispatchError) as caught:
        command.arguments(['{"path": "shelf/add",}'])
    assert caught.value.render().startswith("[error:BadInput] the call is not JSON: ")
    assert caught.value.render().endswith(FORM)


# --- the answer -----------------------------------------------------------------


def test_a_call_is_answered_as_over_mcp_and_its_text_values_are_read_by_the_hints(
    registry,
):
    words = ["shelf/add", "title=Dune", "copies=2", "used=true", 'tags=["sf", "old"]']
    said, well = command.outcome(registry, "create", command.arguments(words))
    assert well
    assert said == "'Dune' x2 used=True tags=['sf', 'old'] call=None"
    assert command.answer(registry, "search", {"q": "dune", "t": "book"}) == (
        "books for dune"
    )
    # help runs nothing, on any tool
    assert command.answer(registry, "get", {"path": "shelf/add?"}).startswith(
        "shelf/add (tool: create): Put a book on the shelf."
    )


def test_a_refused_call_is_answered_with_its_error_and_did_not_go_well(registry):
    said, well = command.outcome(registry, "get", {"path": "shelf/add", "title": "x"})
    assert not well
    assert said.startswith(
        "[error:BadInput] shelf/add goes through the `create` tool, not `get`"
    )
    # also one the action raises
    said, well = command.outcome(
        registry, "create", {"path": "shelf/add", "title": "Necronomicon"}
    )
    assert (said, well) == ("[error:Forbidden] that book stays off the shelf", False)
    assert command.outcome(registry, "create", {"calls": []})[1] is False


def test_the_host_makes_each_checked_call_itself(registry):
    seen: list[str] = []

    def run(bound: Bound) -> str:
        seen.append(bound.action.path)
        return bound.run(["given"])

    said = command.answer(registry, "create", {"path": "shelf/add", "title": "D"}, run)
    assert said.endswith("call=['given', 'D']") and seen == ["shelf/add"]


def test_a_list_of_calls_is_reported_and_went_well_only_if_every_call_did(registry):
    calls = [{"path": "shelf/show", "book": "b1"}, {"path": "shelf/show", "book": "b2"}]
    said, well = command.outcome(registry, "get", {"calls": calls})
    assert well and said.startswith("2 calls, each on its own: 2 ok.")
    said, well = command.outcome(registry, "get", {"calls": [*calls, {"path": "x/y"}]})
    assert not well and said.startswith("3 calls, each on its own: 2 ok, 1 failed (3).")


def test_a_tool_the_host_does_not_have_is_the_callers_error(registry):
    with pytest.raises(ValueError) as caught:
        command.answer(registry, "read", {"path": "shelf/show"})
    assert str(caught.value) == (
        "this host has no tool 'read'; its tools are get, create, destroy, share,"
        " search"
    )


# --- the command ----------------------------------------------------------------

HOST = """\
from mcp_dispatch import Dispatch

from tests.test_command import Shelf

LOG = []


def dispatch() -> Dispatch:
    made = Dispatch()
    made.add("shelf", Shelf)
    return made


def log() -> list:
    return LOG


class Open:
    def __enter__(self):
        LOG.append("opened")
        return LOG

    def __exit__(self, kind, *rest):
        LOG.append("closed" if kind is None else f"left on {kind.__name__}")


def transaction() -> Open:
    return Open()


def broken():
    raise RuntimeError("the store is closed")
"""


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A project whose pyproject names its host; the module, to look into."""
    (tmp_path / "shelfhost.py").write_text(HOST, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "shelfhost", raising=False)
    return importlib.import_module("shelfhost")


def run(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str, str]:
    code = cli.main(["call", *words])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_command_makes_a_call_and_prints_its_answer(host, capsys):
    assert run(capsys, "create", "shelf/add", "title=Dune", "copies=2") == (
        0,
        "'Dune' x2 used=False tags=None call=None\n",
        "",
    )
    assert run(capsys, "create", '{"path": "shelf/add", "title": "Dune"}')[:2] == (
        0,
        "'Dune' x1 used=False tags=None call=None\n",
    )
    assert run(capsys, "search", "q=dune", "t=book") == (0, "books for dune\n", "")
    code, out, _ = run(capsys, "get", "shelf/?")
    assert code == 0 and out.startswith("shelf: Books on a shelf.")


def test_a_refused_call_prints_its_error_and_returns_1(host, capsys):
    code, out, err = run(capsys, "create", "shelf/add", "copies=two")
    assert (code, err) == (1, "")
    assert out.startswith("[error:BadInput] shelf/add: `title` is missing; `copies`: ")


def test_words_that_are_no_call_and_a_tool_that_is_none_return_2(host, capsys):
    code, out, err = run(capsys, "create", "shelf/add", "Dune")
    assert (code, out) == (2, "")
    assert err == f"[error:BadInput] 'Dune' is not <key>=<value>\n{FORM}\n"
    assert run(capsys, "read", "shelf/show", "book=b1") == (
        2,
        "",
        "this host has no tool 'read'; its tools are get, create, destroy, share,"
        " search\n",
    )


def test_the_actions_get_what_the_function_the_project_names_returns(host, capsys):
    code, out, _ = run(
        capsys, "--call", "shelfhost:log", "create", "shelf/add", "title=D"
    )
    assert code == 0 and out.endswith("call=['D']\n")
    assert host.LOG == ["D"]
    # named in the project's settings, and a context manager: entered for
    # each call and left after it
    host.LOG.clear()
    Path("pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n'
        'call = "shelfhost:transaction"\n',
        encoding="utf-8",
    )
    calls = '{"calls": [{"path": "shelf/add", "title": "A"}, {"path": "shelf/add", "title": "B"}]}'
    code, out, _ = run(capsys, "create", calls)
    assert code == 0 and out.startswith("2 calls, each on its own: 2 ok.")
    assert host.LOG == ["opened", "A", "closed", "opened", "B", "closed"]


def test_a_refusal_leaves_the_context_of_its_call_as_an_exception(host, capsys):
    # so that a host's transaction rolls back; the calls beside it go on
    Path("pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n'
        'call = "shelfhost:transaction"\n',
        encoding="utf-8",
    )
    calls = '{"calls": [{"path": "shelf/add", "title": "Necronomicon"}, {"path": "shelf/add", "title": "B"}]}'
    code, out, err = run(capsys, "create", calls)
    assert (code, err) == (1, "")
    assert "[error:Forbidden] that book stays off the shelf" in out
    assert host.LOG == ["opened", "left on DispatchError", "opened", "B", "closed"]
    # a call that is refused before it is made opens nothing
    host.LOG.clear()
    assert run(capsys, "create", "shelf/add", "copies=two")[0] == 1
    assert host.LOG == []


@pytest.mark.parametrize(
    ("spec", "said"),
    [
        ("shelfhost", "call is \"<module>:<name>\"; got 'shelfhost'"),
        (
            "shelfhost:nothing",
            "call shelfhost:nothing cannot be loaded: AttributeError: module"
            " 'shelfhost' has no attribute 'nothing'",
        ),
        (
            "shelfhost:broken",
            "call shelfhost:broken cannot be made: RuntimeError: the store is closed",
        ),
    ],
)
def test_a_call_that_cannot_be_made_returns_1_and_runs_nothing(
    host, capsys, spec, said
):
    assert run(capsys, "--call", spec, "create", "shelf/add", "title=D") == (
        1,
        "",
        f"{said}\n",
    )


def test_an_action_that_fails_for_want_of_its_call_says_how_a_host_names_it(
    host, capsys, monkeypatch
):
    def add(self: Any, call: Any, *, title: str) -> str:
        return str(call.table("books"))

    monkeypatch.setattr(Shelf, "show", action(GET)(add))
    Shelf.show.__doc__ = "Show."
    code, out, err = run(capsys, "get", "shelf/show", "title=D")
    assert (code, out) == (1, "")
    assert err == (
        "the call failed: AttributeError: 'NoneType' object has no attribute"
        " 'table'\n"
        "hint: the action got `None` as `call`. A host says what its actions get:"
        ' call = "<module>:<name>" under [tool.mcp-dispatch] in pyproject.toml, or'
        " --call\n"
    )
    # with a call that was named, the failure is the action's own
    code, out, err = run(
        capsys, "--call", "shelfhost:log", "get", "shelf/show", "title=D"
    )
    assert (code, out) == (1, "")
    assert err == (
        "the call failed: AttributeError: 'list' object has no attribute 'table'\n"
    )
