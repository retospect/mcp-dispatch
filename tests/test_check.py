"""The check, message by message, and the updater that writes what is
generated."""

from __future__ import annotations

import inspect
import json
import shlex
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    Dispatch,
    Plugin,
    Registry,
    Tool,
    action,
    searches,
)
from mcp_dispatch import registry as registry_module
from mcp_dispatch.check import (
    MAX_DOC,
    MAX_SUMMARY,
    nothing_found,
    plugins,
    problems,
    summary,
    update,
)
from tests.helpers import shipping, write_skill

GOOD = """Look at a thing.

Args:
    thing: What to look at, e.g. "coin".

Returns:
    What was seen.

Example:
    get {"path": "toy/go", "thing": "coin"}
"""
EXAMPLE = 'get {"path": "toy/go", "thing": "coin"}'

FOUND = """Find things by a word.

Args:
    q: A word of the name, e.g. "coin".

Returns:
    One line per thing.

Example:
    search {"q": "coin", "t": "thing"}
"""
SOUGHT = 'search {"q": "coin", "t": "thing"}'

ARGS = (
    "toy/go: `Args:` has {has}; the signature has {signature}. One entry per"
    " argument, in the signature's order, and none for the call context"
)
UPDATE = "run `mcp-dispatch update`"
NAME = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md; rename the file"
)
UNPRINTED = (
    "toy/go: the docstring has a section `{name}:`, which help does not print; say"
    " it in the text above `Args:` or under `Returns:`"
)


def write(pinned: Path) -> str:
    """The command that writes this pinned contract, as the check names it:
    the file as a shell takes it, in quotes where it needs them."""
    return f"run `mcp-dispatch update --contract {shlex.quote(str(pinned))}`"


def look(doc: str | None) -> Callable[..., str]:
    def go(self: Any, call: Any, *, thing: str) -> str:
        return thing

    go.__doc__ = doc
    return go


def find(doc: str | None) -> Callable[..., str]:
    def find(self: Any, call: Any, *, q: str) -> str:
        return q

    find.__doc__ = doc
    return find


def toy(
    doc: str | None = "A toy, for the tests.",
    skills: Path | None = None,
    **methods: Callable[..., Any],
) -> Dispatch:
    """A host with one plugin, `toy`, made of these tagged methods."""
    plugin = type("Toy", (Plugin,), {"__doc__": doc, **methods})
    dispatch = Dispatch()
    dispatch.add("toy", plugin if skills is None else shipping(plugin, skills))
    return dispatch


def wrong(doc: str | None) -> list[str]:
    """What the check says of `toy/go(thing)` with this docstring."""
    return problems(toy(go=action(GET)(look(doc))))


def wrong_search(doc: str | None, kinds: Sequence[str] = ("thing",)) -> list[str]:
    """What the check says of the toy's search `find(q)` with this docstring."""
    return problems(toy(find=searches(kinds=list(kinds))(find(doc))))


@pytest.fixture
def from_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """As the command line does it: skills are read from their files."""
    monkeypatch.setattr(registry_module, "default_skills_from", "files")


# --- nothing wrong ---------------------------------------------------------------


def test_a_documented_action_and_a_documented_search_have_no_problems():
    assert wrong(GOOD) == []
    assert wrong_search(FOUND) == []


def test_the_reference_plugin_has_no_problems_with_the_standard_tools(stock):
    dispatch = Dispatch()
    dispatch.add("stock", stock)
    assert problems(dispatch) == []


def test_a_host_without_plugins_has_no_problems_whatever_its_tools():
    # the skill package is checked like any other: its search's example is one
    # the search accepts though no skill is installed and nothing is searched
    assert problems(Dispatch()) == []
    tools = [Tool("write", "Writes."), Tool("read", "Reads.", writes=False)]
    assert problems(Dispatch(tools)) == []


# --- the docstring of a class and of an action ----------------------------------


@pytest.mark.parametrize("doc", [None, "", "  \n  "])
def test_a_plugin_class_without_a_docstring_is_a_problem(doc):
    assert problems(toy(doc, go=action(GET)(look(GOOD)))) == [
        "toy: the plugin class needs a docstring whose first line says what the"
        " package is for"
    ]


def test_a_docstring_without_a_first_line_is_a_problem():
    assert wrong(GOOD.replace("Look at a thing.", "")) == [
        "toy/go: the docstring needs a first line that says what the action does"
    ]


def test_an_action_without_a_docstring_lacks_every_part():
    assert wrong(None) == [
        "toy/go: the docstring needs a first line that says what the action does",
        ARGS.format(has="no entry", signature="thing"),
        "toy/go: the docstring needs `Returns:`, what comes back",
        "toy/go: `Example:` needs exactly one call, written as"
        ' get {"path": "toy/go", ...}; found 0',
    ]


def test_a_first_paragraph_of_more_than_100_characters_is_a_problem():
    first = "Look at a thing" + ", again" * 12 + "."
    assert len(first) == MAX_SUMMARY == 100
    assert wrong(GOOD.replace("Look at a thing.", first)) == []
    assert wrong(GOOD.replace("Look at a thing.", "L" + first)) == [
        "toy/go: the docstring's first line, all the text before the first empty"
        " line, is 101 characters; at most 100"
    ]
    # the paragraph is counted, on however many lines it is written
    lines = first.replace(", again, again.", ",\nagain,\nagain.")
    assert lines.count("\n") == 2
    assert wrong(GOOD.replace("Look at a thing.", lines)) == []
    assert wrong(GOOD.replace("Look at a thing.", lines.replace(".", ",\nagain."))) == [
        "toy/go: the docstring's first line, all the text before the first empty"
        " line, is 107 characters; at most 100"
    ]


@pytest.mark.parametrize(
    ("entries", "has"),
    [
        (None, "no entry"),
        (['colour: Its colour, e.g. "red".'], "colour"),
        (['thing: What, e.g. "coin".', 'colour: Its colour, e.g. "red".'], None),
        (["call: The call.", 'thing: What, e.g. "coin".'], None),
        (["self: The plugin.", 'thing: What, e.g. "coin".'], None),
    ],
)
def test_args_that_do_not_match_the_signature_are_a_problem(entries, has):
    section = "" if entries is None else "Args:\n    " + "\n    ".join(entries) + "\n"
    doc = GOOD.replace('Args:\n    thing: What to look at, e.g. "coin".\n', section)
    assert doc != GOOD
    names = [entry.partition(":")[0] for entry in entries or []]
    assert wrong(doc) == [ARGS.format(has=has or ", ".join(names), signature="thing")]


def test_args_in_another_order_than_the_signature_are_a_problem():
    def go(self: Any, call: Any, *, thing: str, times: int = 1) -> str:
        """Look at a thing.

        Args:
            times: How often, e.g. 2.
            thing: What to look at, e.g. "coin".

        Returns:
            What was seen.

        Example:
            get {"path": "toy/go", "thing": "coin", "times": 2}
        """
        return thing * times

    assert problems(toy(go=action(GET)(go))) == [
        ARGS.format(has="times, thing", signature="thing, times")
    ]


def test_an_argument_without_an_entry_in_args_is_a_problem():
    def go(self: Any, call: Any, *, thing: str, times: int = 1) -> str:
        """Look at a thing.

        Args:
            thing: What to look at, e.g. "coin".

        Returns:
            What was seen.

        Example:
            get {"path": "toy/go", "thing": "coin", "times": 2}
        """
        return thing * times

    assert problems(toy(go=action(GET)(go))) == [
        ARGS.format(has="thing", signature="thing, times")
    ]


def test_args_of_an_action_that_takes_none_are_a_problem():
    def go(self: Any, call: Any) -> str:
        return ""

    go.__doc__ = GOOD.replace(EXAMPLE, 'get {"path": "toy/go"}')
    assert problems(toy(go=action(GET)(go))) == [
        ARGS.format(has="thing", signature="no argument")
    ]
    go.__doc__ = go.__doc__.replace(
        'Args:\n    thing: What to look at, e.g. "coin".\n\n', ""
    )
    assert problems(toy(go=action(GET)(go))) == []


def test_an_argument_without_a_description_is_a_problem():
    assert wrong(GOOD.replace('What to look at, e.g. "coin".', "")) == [
        "toy/go: the argument `thing` needs a description"
    ]


def test_an_argument_without_an_example_value_is_a_problem():
    said = (
        "toy/go: the argument `thing` needs an example value in its description,"
        ' written as: e.g. "..."'
    )
    assert wrong(GOOD.replace(', e.g. "coin"', "")) == [said]
    assert wrong(GOOD.replace("e.g.", "for example")) == [said]
    assert wrong(GOOD.replace("e.g.", "eg")) == [said]
    # on a line of its own it is part of the description
    assert wrong(GOOD.replace(', e.g. "coin".', '.\n        It is e.g. "coin".')) == []


def test_a_fixed_set_of_values_and_a_yes_or_no_need_no_example_value():
    def go(
        self: Any,
        call: Any,
        *,
        side: Literal["heads", "tails"],
        one: Literal["only"] = "only",
        again: bool = False,
        maybe: Literal["heads", "tails"] | None = None,
        perhaps: bool | None = None,
        either: Literal["heads"] | bool | None = None,
    ) -> str:
        """Flip a coin.

        Args:
            side: The side to land on.
            one: The one way to flip it.
            again: Whether to flip it once more.
            maybe: The side it lay on.
            perhaps: Whether it is fair, if that is known.
            either: The side, or whether to choose one.

        Returns:
            The side.

        Example:
            get {"path": "toy/go", "side": "heads"}
        """
        return side

    assert problems(toy(go=action(GET)(go))) == []


def test_any_other_argument_needs_an_example_value_optional_or_not():
    def go(
        self: Any,
        call: Any,
        *,
        times: int | None = None,
        sides: list[Literal["heads", "tails"]] | None = None,
        word: str | bool = False,
    ) -> str:
        """Flip a coin.

        Args:
            times: How often.
            sides: The sides to land on, one after the other.
            word: What to say, or whether to say anything.

        Returns:
            The sides.

        Example:
            get {"path": "toy/go", "times": 2}
        """
        return ""

    assert problems(toy(go=action(GET)(go))) == [
        f"toy/go: the argument `{name}` needs an example value in its description,"
        ' written as: e.g. "..."'
        for name in ("times", "sides", "word")
    ]


def test_a_docstring_without_returns_is_a_problem():
    assert wrong(GOOD.replace("Returns:\n    What was seen.\n", "")) == [
        "toy/go: the docstring needs `Returns:`, what comes back"
    ]
    assert wrong(GOOD.replace("    What was seen.\n", "")) == [
        "toy/go: the docstring needs `Returns:`, what comes back"
    ]


def test_what_a_section_says_may_begin_on_the_line_of_its_name():
    doc = (
        "Look at a thing.\n\n"
        'Arguments:\n    thing: What to look at, e.g. "coin".\n\n'
        "Returns: What was seen.\n\n"
        f"Example: {EXAMPLE}\n"
    )
    assert wrong(doc) == []
    assert wrong(doc.replace("Returns: What was seen.\n\n", "")) == [
        "toy/go: the docstring needs `Returns:`, what comes back"
    ]
    assert wrong(doc.replace("toy/go", "toy/went")) == [
        'toy/go: the example\'s "path" is "toy/went"; write it as'
        ' get {"path": "toy/go", ...}'
    ]


SECTIONS = (
    "Attributes", "Note", "Notes", "Raises", "References", "See Also", "Todo",
    "Warning", "Warnings", "Warns", "Yields",
)  # fmt: skip


@pytest.mark.parametrize("name", SECTIONS)
def test_a_section_that_help_does_not_print_is_a_problem(name):
    section = f"{name}:\n    ValueError: When there is no such thing.\n\n"
    said = [UNPRINTED.format(name=name)]
    # wherever it stands: it is no part of the section before it
    assert wrong(GOOD.replace("Args:", f"{section}Args:")) == said
    assert wrong(GOOD.replace("Returns:", f"{section}Returns:")) == said
    assert wrong(GOOD.replace("Example:", f"{section}Example:")) == said
    assert wrong(GOOD + f"\n{section}") == said
    # also when what it says begins on its own line, once the sections have begun
    inline = f"{name}: ValueError when there is no such thing.\n\n"
    assert wrong(GOOD.replace("Returns:", f"{inline}Returns:")) == said
    assert wrong(GOOD.replace("Example:", f"{inline}Example:")) == said
    assert wrong(GOOD + f"\n{inline}") == said


@pytest.mark.parametrize("name", SECTIONS)
def test_such_a_name_before_a_sentence_of_the_text_above_the_sections_is_no_problem(
    name,
):
    # "Note: it looks only once." there is text that help prints, not a section
    sentence = f"{name}: it looks only once,\nhowever often it is asked.\n\n"
    doc = GOOD.replace("Args:", f"{sentence}Args:")
    assert wrong(doc) == []
    dispatch = toy(go=action(GET)(look(doc)))
    assert dispatch.registry.help("toy/go").splitlines()[:3] == [
        "toy/go (tool: get): Look at a thing.",
        f"{name}: it looks only once, however often it is asked.",
        "Arguments:",
    ]
    # the same name further down is a section all the same
    assert wrong(doc + f"\n{name}: once.\n") == [UNPRINTED.format(name=name)]


def test_each_section_that_help_does_not_print_is_a_problem_once():
    doc = GOOD.replace("Returns:\n    What was seen.\n\n", "") + (
        "\nRaises:\n    ValueError: When there is no such thing.\n"
        "\nNote:\n    It looks once.\n"
        "\nRaises:\n    KeyError: When it is gone.\n"
    )
    # they come after what the docstring lacks and before what its example lacks
    assert wrong(doc.replace("toy/go", "toy/went")) == [
        "toy/go: the docstring needs `Returns:`, what comes back",
        UNPRINTED.format(name="Raises"),
        UNPRINTED.format(name="Note"),
        'toy/go: the example\'s "path" is "toy/went"; write it as'
        ' get {"path": "toy/go", ...}',
    ]
    assert wrong_search(FOUND + "\nYields:\n    Things.\n") == [
        "toy: the search (find): the docstring has a section `Yields:`, which help"
        " does not print; say it in the text above `Args:` or under `Returns:`"
    ]


def test_a_docstring_of_more_than_2000_characters_is_a_problem():
    def padded(more: int) -> str:
        return GOOD.replace("thing.\n", "thing.\n\n" + "x" * more + "\n", 1)

    room = MAX_DOC - len(inspect.cleandoc(padded(0)))
    assert MAX_DOC == 2000 and room > 0
    assert wrong(padded(room)) == []
    assert wrong(padded(room + 1)) == [
        "toy/go: the docstring is 2001 characters; at most 2000. What an assistant"
        " needs only sometimes goes into a skill"
    ]


# --- the example of an action ---------------------------------------------------


@pytest.mark.parametrize(
    ("example", "found"),
    [
        ("", 0),
        ("Look at the coin.", 0),
        ('{"path": "toy/go", "thing": "coin"}', 0),
        ('get{"path": "toy/go", "thing": "coin"}', 0),
        ('read {"path": "toy/go", "thing": "coin"}', 0),
        (f"{EXAMPLE}\n    {EXAMPLE}", 2),
        (f'{EXAMPLE} or get {{"path": "toy/go", "thing": "cup"}}', 2),
        (f'{EXAMPLE} then search {{"q": "coin"}}', 2),
        ('get {"calls": [{"path": "toy/go", "thing": "a"}, {"path": "toy/go"}]}', 2),
    ],
)
def test_an_example_is_exactly_one_call(example, found):
    assert wrong(GOOD.replace(EXAMPLE, example)) == [
        "toy/go: `Example:` needs exactly one call, written as"
        f' get {{"path": "toy/go", ...}}; found {found}'
    ]


def test_calls_in_an_example_stand_alone():
    one = '{"path": "toy/go", "thing": "coin"}'
    assert wrong(GOOD.replace(EXAMPLE, f'get {{"calls": [{one}]}}')) == []
    # beside other keys the dispatcher refuses the call whole
    example = f'get {{"path": "toy/go", "thing": "coin", "calls": [{one}]}}'
    assert wrong(GOOD.replace(EXAMPLE, example)) == [
        'toy/go: `Example:` "calls" stands alone in an example, each call inside it'
        " with its own arguments: {'path': 'toy/go', 'thing': 'coin', 'calls':"
        " [{'path': 'toy/go', 'thing': 'coin'}]}"
    ]


def test_a_docstring_without_an_example_is_a_problem():
    assert wrong(GOOD.replace(f"Example:\n    {EXAMPLE}\n", "")) == [
        "toy/go: `Example:` needs exactly one call, written as"
        ' get {"path": "toy/go", ...}; found 0'
    ]
    # the section may be called `Examples:`; it holds one call all the same
    assert wrong(GOOD.replace("Example:", "Examples:")) == []


def test_an_example_through_another_tool_than_the_actions_is_a_problem():
    assert wrong(GOOD.replace(EXAMPLE, EXAMPLE.replace("get", "create"))) == [
        "toy/go: the example goes through `create`; the action is tagged for `get`:"
        ' write it as get {"path": "toy/go", ...}'
    ]
    made = toy(go=action(CREATE)(look(GOOD)))
    assert problems(made) == [
        "toy/go: the example goes through `get`; the action is tagged for `create`:"
        ' write it as create {"path": "toy/go", ...}'
    ]


@pytest.mark.parametrize(
    ("example", "has"),
    [
        ('get {"path": "toy/went", "thing": "coin"}', '"toy/went"'),
        ('get {"path": "toy/go?", "thing": "coin"}', '"toy/go?"'),
        ('get {"path": "go", "thing": "coin"}', '"go"'),
        ('get {"path": " toy/go ", "thing": "coin"}', '" toy/go "'),
        ('get {"path": null, "thing": "coin"}', "null"),
        # a wrong path is said first, wherever it stands
        ('get {"thing": "coin", "path": "toy/went"}', '"toy/went"'),
    ],
)
def test_an_example_names_the_path_of_its_action(example, has):
    assert wrong(GOOD.replace(EXAMPLE, example)) == [
        f'toy/go: the example\'s "path" is {has}; write it as'
        ' get {"path": "toy/go", ...}'
    ]


def test_an_example_names_its_path_first():
    after = 'toy/go: the example has "path" after other keys; write it first: '
    assert wrong(GOOD.replace(EXAMPLE, 'get {"thing": "coin", "path": "toy/go"}')) == [
        after + 'get {"path": "toy/go", ...}'
    ]
    # the call to write is the action's own: its tool, its path
    example = 'create {"thing": "coin", "path": "toy/go"}'
    made = toy(go=action(CREATE)(look(GOOD.replace(EXAMPLE, example))))
    assert problems(made) == [after + 'create {"path": "toy/go", ...}']


@pytest.mark.parametrize(
    ("arguments", "refusal"),
    [
        ("", "toy/go: `thing` is missing"),
        (', "thing": "coin", "colour": "red"', "toy/go: unknown argument `colour`"),
        (', "thing": 5', "toy/go: `thing`: Input should be a valid string (string)"),
        (
            ', "colour": "red"',
            "toy/go: unknown argument `colour`; `thing` is missing",
        ),
    ],
)
def test_an_example_the_signature_does_not_accept_is_a_problem(arguments, refusal):
    example = f'get {{"path": "toy/go"{arguments}}}'
    assert wrong(GOOD.replace(EXAMPLE, example)) == [
        f"toy/go: the example is not a call it accepts: {refusal}"
    ]


def test_an_example_that_is_not_json_is_a_problem():
    example = 'get {"path": "toy/go", "thing": coin}'
    assert wrong(GOOD.replace(EXAMPLE, example)) == [
        f"toy/go: `Example:` the example `{example}` is not JSON: Expecting value"
        " at `coin}`"
    ]
    # a blank that is no string is told how a blank is written
    example = 'get {"path": "toy/go", "thing": <the thing>}'
    assert wrong(GOOD.replace(EXAMPLE, example)) == [
        f"toy/go: `Example:` the example `{example}` is not JSON: Expecting value"
        " at `<the thing>}`. An example is the call as it is sent. A blank to fill"
        ' is a string, quotes included: "<the id>". A number or true/false has no'
        " blank: write a real value, e.g. 5"
    ]
    assert wrong(GOOD.replace(EXAMPLE, 'get {"path": "toy/go", "thing": "<it>"}')) == []
    assert wrong(GOOD.replace(EXAMPLE, 'get {"thing": "coin"}')) == [
        "toy/go: `Example:` an example call has no path: {'thing': 'coin'}"
    ]


def test_an_example_is_written_with_the_hosts_own_tools():
    def host(doc: str) -> Dispatch:
        tools = [Tool("read", "Reads.", writes=False), Tool("write", "Writes.")]
        methods = {"__doc__": "A toy.", "go": action("read")(look(doc))}
        dispatch = Dispatch(tools)
        dispatch.add("toy", type("Toy", (Plugin,), methods))
        return dispatch

    assert problems(host(GOOD.replace("get {", "read {"))) == []
    # `get` is no tool of this host, so what follows it is no call
    assert problems(host(GOOD)) == [
        "toy/go: `Example:` needs exactly one call, written as"
        ' read {"path": "toy/go", ...}; found 0'
    ]
    assert problems(host(GOOD.replace("get {", "write {"))) == [
        "toy/go: the example goes through `write`; the action is tagged for `read`:"
        ' write it as read {"path": "toy/go", ...}'
    ]


# --- the example of a search ----------------------------------------------------


def test_the_problems_of_a_search_name_its_package_and_its_method():
    assert wrong_search(None) == [
        "toy: the search (find): the docstring needs a first line that says what"
        " the action does",
        "toy: the search (find): `Args:` has no entry; the signature has q. One"
        " entry per argument, in the signature's order, and none for the call"
        " context",
        "toy: the search (find): the docstring needs `Returns:`, what comes back",
        "toy: the search (find): `Example:` needs exactly one call, written as"
        " search {...}; found 0",
    ]


@pytest.mark.parametrize(
    "example",
    [
        'search {"path": "search", "q": "coin"}',
        'search {"path": "toy/find", "q": "coin"}',
        'search {"q": "coin", "path": "search?"}',
    ],
)
def test_the_example_of_a_search_takes_no_path(example):
    assert wrong_search(FOUND.replace(SOUGHT, example)) == [
        "toy: the search (find): a search takes no path: write the example as"
        " search {...}"
    ]


def test_the_example_of_a_search_goes_through_the_search_tool():
    for example in (
        'get {"path": "toy/find", "q": "coin"}',
        'get {"path": "search", "q": "coin", "t": "thing"}',
    ):
        assert wrong_search(FOUND.replace(SOUGHT, example)) == [
            "toy: the search (find): the example goes through `get`; the action is"
            " tagged for `search`: write it as search {...}"
        ]
    assert wrong_search(FOUND.replace(SOUGHT, f"{SOUGHT}, {SOUGHT}")) == [
        "toy: the search (find): `Example:` needs exactly one call, written as"
        " search {...}; found 2"
    ]


def test_the_example_of_a_search_is_one_its_method_accepts():
    # `t` chooses the package and is not the method's argument
    assert wrong_search(FOUND.replace(SOUGHT, 'search {"q": "coin"}')) == []
    assert wrong_search(FOUND.replace(SOUGHT, 'search {"t": "thing"}')) == [
        "toy: the search (find): the example is not a call it accepts: search: `q`"
        " is missing"
    ]
    assert wrong_search(FOUND.replace(SOUGHT, 'search {"q": "coin", "n": 3}')) == [
        "toy: the search (find): the example is not a call it accepts: search:"
        " unknown argument `n`"
    ]
    assert wrong_search(FOUND.replace(SOUGHT, 'search {"q": coin}')) == [
        'toy: the search (find): `Example:` the example `search {"q": coin}` is not'
        " JSON: Expecting value at `coin}`"
    ]


def test_the_example_of_a_search_names_a_kind_its_method_finds():
    def kinds(*names: str, t: str) -> list[str]:
        doc = FOUND.replace('"t": "thing"', f'"t": "{t}"')
        return problems(toy(find=searches(kinds=names)(find(doc))))

    said = (
        'toy: the search (find): the example searches with "t": "book", which this'
        " method does not find; its kinds are "
    )
    # at run time `t` chooses the package: with another kind this one is not asked
    assert kinds("thing", t="book") == [said + "thing"]
    assert kinds("thing", "coin", t="book") == [said + "thing, coin"]
    # one of its kinds, as the search itself reads it
    assert kinds("thing", t="thing") == []
    assert kinds("thing", "coin", t="coin") == []
    assert kinds("thing", t=" Thing ") == []
    # without `t` every package is asked, this one too
    assert wrong_search(FOUND.replace(SOUGHT, 'search {"q": "coin"}')) == []
    # a method that names no kind finds every kind nobody else names
    assert kinds(t="book") == []


@pytest.mark.parametrize(
    "t", ['["thing", "coin"]', '["thing"]', "5", "true", '{"kind": "thing"}']
)
def test_the_example_of_a_search_names_its_kind_as_one_text(t):
    # the search refuses a `t` that is no text: "`t` is one kind"
    example = f'search {{"q": "coin", "t": {t}}}'
    said = [
        f'toy: the search (find): the example searches with "t": {t}; `t` is one'
        " kind, written as text"
    ]
    assert wrong_search(FOUND.replace(SOUGHT, example)) == said
    # also for a method that names no kind, which would take any that is text
    assert wrong_search(FOUND.replace(SOUGHT, example), kinds=()) == said
    # a text that is empty is no kind of this method's
    empty = 'search {"q": "coin", "t": ""}'
    assert wrong_search(FOUND.replace(SOUGHT, empty)) == [
        'toy: the search (find): the example searches with "t": "", which this'
        " method does not find; its kinds are thing"
    ]
    # `null` is no kind: the example is one without `t`
    assert wrong_search(FOUND.replace(SOUGHT, 'search {"q": "coin", "t": null}')) == []


# --- the skills -----------------------------------------------------------------


def look_twice(tmp_path: Path, body: str = f"Look twice: {EXAMPLE}") -> Path:
    return write_skill(tmp_path / "skills", "look-twice", title="Look twice", body=body)


def with_skill(tmp_path: Path, body: str = f"Look twice: {EXAMPLE}") -> Dispatch:
    """The toy with one skill, `look-twice`, of this text."""
    look_twice(tmp_path, body)
    return toy(skills=tmp_path / "skills", go=action(GET)(look(GOOD)))


def test_a_skill_whose_header_cannot_be_read_is_a_problem(tmp_path, from_files):
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "look-twice.md").write_text(
        "---\ntitle: Look twice\n---\n", encoding="utf-8"
    )
    (skills / "torn.md").write_text("---\ntitle: Torn\n", encoding="utf-8")
    # an index is not asked for while a skill is wrong
    assert problems(toy(skills=skills, go=action(GET)(look(GOOD)))) == [
        "toy: skills/look-twice.md: the header needs `summary: <one line>`",
        "toy: skills/look-twice.md: the header needs `answers:` with one or more"
        " `- <question>` lines, the questions this skill answers",
        "toy: skills/torn.md: the header is not closed (a second line `---`)",
    ]


def test_a_skill_whose_file_is_not_named_in_lower_case_is_a_problem(
    tmp_path, from_files
):
    dispatch = with_skill(tmp_path)
    update(dispatch)
    assert problems(dispatch) == []
    skills = tmp_path / "skills"
    loud = write_skill(skills, "Keep-Stock", title="Keep the stock")
    # `skill/get` asks for a name in lower case: this one would never be found
    assert problems(dispatch) == [f"toy: skills/Keep-Stock.md: {NAME}"]
    loud.unlink()
    write_skill(skills, "keep-stock", title="Keep the stock")
    assert problems(dispatch) == [f"toy: skills/index.json is out of date; {UPDATE}"]
    assert update(dispatch) == [f"wrote {skills / 'index.json'}"]
    assert problems(dispatch) == []


def test_a_skill_with_an_example_that_is_not_a_call_is_a_problem(tmp_path, from_files):
    example = 'get {"path": "toy/go", "thing": coin}'
    assert problems(with_skill(tmp_path, f"Look: {example}\nThen look again.")) == [
        f"toy: skills/look-twice.md: the example `{example}` is not JSON: Expecting"
        " value at `coin}`"
    ]
    example = 'get {"path": "toy/go", "thing": <the thing>}'
    assert problems(with_skill(tmp_path, f"Look: {example}")) == [
        f"toy: skills/look-twice.md: the example `{example}` is not JSON: Expecting"
        " value at `<the thing>}`. An example is the call as it is sent. A blank to"
        ' fill is a string, quotes included: "<the id>". A number or true/false has'
        " no blank: write a real value, e.g. 5"
    ]
    both = 'get {"path": "toy/go", "thing": "x", "calls": [{"path": "toy/go"}]}'
    assert problems(with_skill(tmp_path, f"Look: {both}")) == [
        'toy: skills/look-twice.md: "calls" stands alone in an example, each call'
        " inside it with its own arguments: {'path': 'toy/go', 'thing': 'x',"
        " 'calls': [{'path': 'toy/go'}]}"
    ]
    assert problems(with_skill(tmp_path, 'Look: get {"thing": "coin"}')) == [
        "toy: skills/look-twice.md: an example call has no path: {'thing': 'coin'}"
    ]


@pytest.mark.parametrize(
    ("call", "refusal"),
    [
        ('get {"path": "toy/went", "thing": "coin"}', "toy has no action 'went'"),
        ('get {"path": "toys/go", "thing": "coin"}', "no package 'toys' is installed"),
        (
            'create {"path": "toy/go", "thing": "coin"}',
            "toy/go goes through the `get` tool, not `create`",
        ),
        ('get {"path": "toy/go"}', "toy/go: `thing` is missing"),
        ('get {"path": "toy/go", "thing": "coin", "n": 2}', "unknown argument `n`"),
        (
            'search {"q": "coin", "t": "thing"}',
            "nothing installed here finds the kind 'thing'",
        ),
        ('get {"path": "search", "q": "coin"}', "the search is a tool of its own"),
    ],
)
def test_a_skill_with_an_example_that_is_refused_is_a_problem(
    tmp_path, from_files, call, refusal
):
    dispatch = with_skill(tmp_path, f"First {EXAMPLE}, then {call}.")
    update(dispatch)
    found = problems(dispatch)
    assert len(found) == 1
    assert found[0].startswith(
        f"toy: skills/look-twice.md: {call} is not a call that is accepted: "
    )
    assert refusal in found[0]


def test_every_refused_example_of_a_skill_is_a_problem_of_its_own(tmp_path, from_files):
    body = (
        '1. get {"path": "toy/went"}\n'
        '2. get {"path": "toy/go", "thing": "<the thing\'s name>"}\n'
        '3. get {"calls": [{"path": "toy/go", "thing": "cup"}, {"path": "toy/go"}]}\n'
        '4. search {"q": "look twice", "t": "skill"}\n'
    )
    assert problems(with_skill(tmp_path, body)) == [
        'toy: skills/look-twice.md: get {"path": "toy/went"} is not a call that is'
        " accepted: toy has no action 'went'",
        'toy: skills/look-twice.md: get {"path": "toy/go"} is not a call that is'
        " accepted: toy/go: `thing` is missing",
    ]


@pytest.mark.parametrize("path", ["toy/go?", "toy/?", "?", "search?", "toy/go/thing?"])
def test_a_skill_with_an_example_that_asks_for_help_is_a_problem(
    tmp_path, from_files, path
):
    dispatch = with_skill(tmp_path, f'Read get {{"path": "{path}"}} first.')
    assert problems(dispatch) == [
        f'toy: skills/look-twice.md: get {{"path": "{path}"}} asks for help; an'
        " example in a skill is a call that does something"
    ]


def test_skills_without_an_index_are_a_problem(tmp_path, from_files):
    dispatch = with_skill(tmp_path)
    assert problems(dispatch) == [f"toy: skills/index.json is missing; {UPDATE}"]
    # a directory with no skill in it needs none
    (tmp_path / "skills" / "look-twice.md").unlink()
    assert problems(dispatch) == []


def test_an_index_that_does_not_say_what_the_headers_say_is_a_problem(
    tmp_path, from_files
):
    stale = [f"toy: skills/index.json is out of date; {UPDATE}"]
    skills = tmp_path / "skills"
    index = skills / "index.json"
    dispatch = with_skill(tmp_path)
    update(dispatch)
    current = index.read_text(encoding="utf-8")
    assert problems(dispatch) == []
    # a header changed
    write_skill(skills, "look-twice", title="Look again", body=f"Look: {EXAMPLE}")
    assert problems(dispatch) == stale
    # the text names another call
    look_twice(tmp_path, 'Find it: search {"q": "look", "t": "skill"}')
    assert problems(dispatch) == stale
    look_twice(tmp_path)
    assert problems(dispatch) == []
    # a skill more, a skill less
    write_skill(skills, "look-once")
    assert problems(dispatch) == stale
    (skills / "look-once.md").unlink()
    (skills / "look-twice.md").unlink()
    assert problems(dispatch) == stale
    # the file is compared as it is written
    look_twice(tmp_path)
    index.write_text(json.dumps(json.loads(current)), encoding="utf-8")
    assert problems(dispatch) == stale
    index.write_text(current, encoding="utf-8")
    assert problems(dispatch) == []


def test_a_host_that_runs_on_the_index_is_checked_against_the_files(tmp_path, stock):
    dispatch = Dispatch()
    dispatch.add("stock", stock)
    assert dispatch.registry.skills_from == "index"
    skill = tmp_path / "reference" / "skills" / "keep-stock.md"
    text = skill.read_text(encoding="utf-8")
    skill.write_text(text.replace("Keep the stock", "Hold the stock"), encoding="utf-8")
    assert problems(dispatch) == [f"stock: skills/index.json is out of date; {UPDATE}"]
    skill.write_text(text.replace("stock/show", "stock/look"), encoding="utf-8")
    assert problems(dispatch) == [
        'stock: skills/keep-stock.md: get {"path": "stock/look", "item": "<the'
        " item's name>\"} is not a call that is accepted: stock has no action"
        " 'look'"
    ]
    skill.write_text(text.replace("summary:", "sum:"), encoding="utf-8")
    assert problems(dispatch) == [
        "stock: skills/keep-stock.md: the header needs `summary: <one line>`"
    ]


# --- the initial message, the contract ------------------------------------------


def test_an_initial_message_over_its_limit_is_a_problem():
    dispatch = Dispatch()
    dispatch.add_initial_message("x" * 1000)
    dispatch.add_initial_message("y" * 998)
    assert problems(dispatch) == []
    dispatch.add_initial_message("z")
    assert problems(dispatch) == [
        "the initial message is 2003 characters; the limit is 2000. An assistant"
        " reads it in every conversation: move what is not needed at once into a"
        " skill, or raise the limit with Dispatch(initial_limit=...)"
    ]
    unlimited = Dispatch(initial_limit=None)
    unlimited.add_initial_message("x" * 5000)
    assert problems(unlimited) == []


def test_a_pinned_contract_that_is_missing_is_a_problem(tmp_path):
    pinned = tmp_path / "tests" / "contract.json"
    dispatch = toy(go=action(GET)(look(GOOD)))
    assert problems(dispatch, contract=pinned) == [
        f"the pinned contract {pinned} is missing; {write(pinned)}"
    ]
    assert problems(dispatch) == []


def test_what_is_said_of_a_pinned_contract_names_the_command_that_writes_it(
    tmp_path, monkeypatch
):
    # as a project names it, and as the command line passes it on
    monkeypatch.chdir(tmp_path)
    pinned = Path("tests/contract.json")
    command = "run `mcp-dispatch update --contract tests/contract.json`"
    dispatch = toy(go=action(GET)(look(GOOD)))
    assert problems(dispatch, contract=pinned) == [
        f"the pinned contract tests/contract.json is missing; {command}"
    ]
    pinned.parent.mkdir()
    pinned.write_text("{", encoding="utf-8")
    (said,) = problems(dispatch, contract=pinned)
    assert said.startswith(
        "the pinned contract tests/contract.json cannot be read (JSONDecodeError("
    )
    assert said.endswith(f"); {command}")
    pinned.write_text("{}", encoding="utf-8")
    assert problems(dispatch, contract=pinned) == [
        "the paths or their arguments differ from the pinned contract"
        f" tests/contract.json. If the change is meant, {command}; callers will"
        " have to follow it"
    ]
    assert update(dispatch, contract=pinned) == ["wrote tests/contract.json"]
    assert problems(dispatch, contract=pinned) == []


@pytest.mark.parametrize(
    ("file", "quoted"),
    [
        ("my dir/contract.json", "'my dir/contract.json'"),
        ("tests/contract (1).json", "'tests/contract (1).json'"),
        ("lab's/contract.json", "'lab'\"'\"'s/contract.json'"),
        ("$HOME/contract.json", "'$HOME/contract.json'"),
        # what a shell takes as it is, is written as it is
        ("tests/pinned-contract_v2.json", "tests/pinned-contract_v2.json"),
    ],
)
def test_the_command_names_the_contract_as_a_shell_takes_it(
    tmp_path, monkeypatch, file, quoted
):
    monkeypatch.chdir(tmp_path)
    pinned = Path(file)
    command = f"run `mcp-dispatch update --contract {quoted}`"
    assert shlex.split(command.split("`")[1])[-1] == file
    dispatch = toy(go=action(GET)(look(GOOD)))
    # the file is named as it is, the command with it in quotes
    assert problems(dispatch, contract=pinned) == [
        f"the pinned contract {file} is missing; {command}"
    ]
    pinned.parent.mkdir(parents=True, exist_ok=True)
    pinned.write_text("{", encoding="utf-8")
    (said,) = problems(dispatch, contract=pinned)
    assert said.startswith(f"the pinned contract {file} cannot be read (")
    assert said.endswith(f"); {command}")
    pinned.write_text("{}", encoding="utf-8")
    assert problems(dispatch, contract=pinned) == [
        f"the paths or their arguments differ from the pinned contract {file}. If"
        f" the change is meant, {command}; callers will have to follow it"
    ]


def test_a_pinned_contract_that_says_what_the_host_has_is_no_problem(tmp_path):
    pinned = tmp_path / "contract.json"
    dispatch = toy(go=action(GET)(look(GOOD)), find=searches(["thing"])(find(FOUND)))
    assert update(dispatch, contract=pinned) == [f"wrote {pinned}"]
    assert problems(dispatch, contract=pinned) == []
    said = json.loads(pinned.read_text(encoding="utf-8"))
    assert said["toy/go"] == {
        "tool": "get",
        "kinds": [],
        "arguments": {"thing": {"schema": {"type": "string"}}},
    }
    assert said["search"] == {
        "toy": {
            "tool": "search",
            "kinds": ["thing"],
            "arguments": {"q": {"schema": {"type": "string"}}},
        }
    }
    assert sorted(said) == ["search", "skill/get", "skill/list", "toy/go"]
    # what it says counts, not how it is written
    pinned.write_text(json.dumps(said, indent=4, sort_keys=True), encoding="utf-8")
    assert problems(dispatch, contract=pinned) == []


def changed_toys() -> dict[str, dict[str, Any]]:
    def more(self: Any, call: Any, *, thing: str, times: int = 1) -> str:
        return thing

    def other_default(self: Any, call: Any, *, thing: str = "coin") -> str:
        return thing

    def other_type(self: Any, call: Any, *, thing: int) -> str:
        return str(thing)

    return {
        "an argument more": {"go": action(GET)(more)},
        "a default": {"go": action(GET)(other_default)},
        "another type": {"go": action(GET)(other_type)},
        "another tool": {"go": action(CREATE)(look(GOOD))},
        "another name": {"went": action(GET)(look(GOOD))},
        "a kind": {"go": action(GET, kinds=["coin"])(look(GOOD))},
        "an action more": {"go": action(GET)(look(GOOD)), "to": action(GET)(look(""))},
        "a search": {
            "go": action(GET)(look(GOOD)),
            "find": searches(["thing"])(find(FOUND)),
        },
        "no action": {},
    }


@pytest.mark.parametrize("change", list(changed_toys()))
def test_a_pinned_contract_that_differs_from_the_host_is_a_problem(tmp_path, change):
    pinned = tmp_path / "contract.json"
    update(toy(go=action(GET)(look(GOOD))), contract=pinned)
    changed = toy(**changed_toys()[change])
    differs = (
        f"the paths or their arguments differ from the pinned contract {pinned}."
        f" If the change is meant, {write(pinned)}; callers will have to follow it"
    )
    assert problems(changed, contract=pinned)[-1] == differs
    assert differs not in problems(changed)
    # a deliberate change is written, and the check is content
    assert update(changed, contract=pinned) == [f"wrote {pinned}"]
    assert differs not in problems(changed, contract=pinned)


@pytest.mark.parametrize("text", ["", "<<<<<<< HEAD\n{}\n", '{"toy/go": '])
def test_a_pinned_contract_that_cannot_be_read_is_a_problem(tmp_path, text):
    pinned = tmp_path / "contract.json"
    pinned.write_text(text, encoding="utf-8")
    dispatch = toy(go=action(GET)(look(GOOD)))
    found = problems(dispatch, contract=pinned)
    assert len(found) == 1
    assert found[0].startswith(f"the pinned contract {pinned} cannot be read (")
    assert found[0].endswith(f"); {write(pinned)}")
    assert update(dispatch, contract=pinned) == [f"wrote {pinned}"]
    assert problems(dispatch, contract=pinned) == []


@pytest.mark.parametrize("text", ["null", "[]", "{}", '"contract"', "0"])
def test_a_pinned_contract_that_holds_something_else_differs(tmp_path, text):
    pinned = tmp_path / "contract.json"
    pinned.write_text(text, encoding="utf-8")
    assert problems(toy(go=action(GET)(look(GOOD))), contract=pinned) == [
        f"the paths or their arguments differ from the pinned contract {pinned}."
        f" If the change is meant, {write(pinned)}; callers will have to follow it"
    ]


def test_the_problems_come_package_by_package_then_the_host(tmp_path, from_files):
    methods = {
        "show": action(GET)(look(GOOD.replace("toy/go", "toy/show"))),
        "go": action(GET)(look(GOOD.replace("Returns:\n    What was seen.\n", ""))),
        "find": searches()(find(FOUND.replace("Find things by a word.", ""))),
    }
    write_skill(tmp_path / "skills", "look-twice", body='get {"path": "toy/went"}')
    dispatch = toy(None, tmp_path / "skills", **methods)
    dispatch.add("more", type("More", (Plugin,), {}))
    dispatch.add_initial_message("x" * 2001)
    pinned = tmp_path / "contract.json"
    no_docstring = (
        ": the plugin class needs a docstring whose first line says what the"
        " package is for"
    )
    # a package's class, its methods by their names, its skills; then the host's
    assert problems(dispatch, contract=pinned) == [
        f"toy{no_docstring}",
        "toy: the search (find): the docstring needs a first line that says what"
        " the action does",
        "toy/go: the docstring needs `Returns:`, what comes back",
        'toy: skills/look-twice.md: get {"path": "toy/went"} is not a call that is'
        " accepted: toy has no action 'went'",
        f"more{no_docstring}",
        "the initial message is 2001 characters; the limit is 2000. An assistant"
        " reads it in every conversation: move what is not needed at once into a"
        " skill, or raise the limit with Dispatch(initial_limit=...)",
        f"the pinned contract {pinned} is missing; {write(pinned)}",
    ]


# --- the summary, and a host without plugins ------------------------------------


def test_the_summary_counts_what_the_plugins_brought_and_what_is_read_first(stock):
    dispatch = Dispatch()
    tools = sum(dispatch.first_read().values())
    assert tools > 0
    # the package that reads the skills is the library's own: it is not counted,
    # nor are its two actions and its search
    dispatch.add("stock", stock)
    assert summary(dispatch) == (
        "ok: 1 package, 3 published methods, 1 skill. Read before the first call:"
        f" {tools} characters (the initial message 0, 5 tools {tools})."
    )
    dispatch.add("toy", type("Toy", (Plugin,), {"go": action(GET)(look(GOOD))}))
    dispatch.add_initial_message("You keep the stock of the lab.")
    assert summary(dispatch) == (
        "ok: 2 packages, 4 published methods, 1 skill. Read before the first call:"
        f" {tools + 30} characters (the initial message 30, 5 tools {tools})."
    )
    assert summary(toy(go=action(GET)(look(GOOD)))).startswith(
        "ok: 1 package, 1 published method, 0 skills. Read before the first call: "
    )


def test_the_summary_counts_the_hosts_own_tools():
    tools = [Tool("read", "Reads.", writes=False), Tool("write", "Writes.")]
    dispatch = Dispatch(tools)
    dispatch.add("toy", type("Toy", (Plugin,), {"go": action("read")(look(GOOD))}))
    said = summary(dispatch)
    assert said.startswith("ok: 1 package, 1 published method, 0 skills.")
    assert "(the initial message 0, 3 tools " in said


def test_the_plugins_of_a_host_are_its_packages_but_the_one_that_reads_the_skills(
    stock,
):
    dispatch = Dispatch()
    assert list(dispatch.registry.packages) == ["skill"]
    assert plugins(dispatch.registry) == []
    dispatch.add("stock", stock)
    dispatch.add("toy", type("Toy", (Plugin,), {}))
    packages = dispatch.registry.packages
    assert plugins(dispatch.registry) == [packages["stock"], packages["toy"]]


def test_a_host_without_plugins_is_told_where_a_plugin_is_listed():
    assert nothing_found(Dispatch()) == (
        "no plugin was found, so nothing was checked. List the plugin class in"
        ' pyproject.toml under [project.entry-points."mcp_dispatch.plugins"] and'
        " install the project again (`uv run` does that by itself)"
    )
    # the group is the host's own
    assert nothing_found(Dispatch(group="lab.plugins")) == (
        "no plugin was found, so nothing was checked. List the plugin class in"
        ' pyproject.toml under [project.entry-points."lab.plugins"] and'
        " install the project again (`uv run` does that by itself)"
    )
    # the check itself finds nothing wrong with such a host: the command line
    # says this in place of `ok`
    assert problems(Dispatch()) == problems(Dispatch(group="lab.plugins")) == []


# --- the updater ----------------------------------------------------------------


def test_update_writes_the_index_and_says_what_it_did(tmp_path, from_files):
    dispatch = with_skill(tmp_path)
    index = tmp_path / "skills" / "index.json"
    assert update(dispatch) == [f"wrote {index}"]
    assert json.loads(index.read_text(encoding="utf-8")) == {
        "skills": {
            "look-twice": {
                "title": "Look twice",
                "summary": "record who borrowed a book and get it back",
                "answers": ["how do I lend a book to someone?"],
                "uses": ["toy/go"],
            }
        }
    }
    assert problems(dispatch) == []
    assert update(dispatch) == [f"unchanged {index}"]
    # a host that runs takes the plugin with it
    running = Registry(skills_from="index")
    running.register("toy", dispatch.registry.packages["toy"].plugin.__class__)
    assert list(running.skills) == ["look-twice"]
    # after a change it is written again
    write_skill(tmp_path / "skills", "look-once", title="Look once")
    assert update(dispatch) == [f"wrote {index}"]
    assert list(json.loads(index.read_text(encoding="utf-8"))["skills"]) == [
        "look-once",
        "look-twice",
    ]
    assert problems(dispatch) == []


def test_update_leaves_a_current_index_alone(stock, tmp_path):
    dispatch = Dispatch()
    dispatch.add("stock", stock)
    index = tmp_path / "reference" / "skills" / "index.json"
    before = index.stat().st_mtime_ns
    assert update(dispatch) == [f"unchanged {index}"]
    assert index.stat().st_mtime_ns == before
    assert problems(dispatch) == []


def test_update_writes_nothing_when_a_skill_cannot_be_read(tmp_path, from_files):
    dispatch = with_skill(tmp_path)
    update(dispatch)
    index = tmp_path / "skills" / "index.json"
    before = index.read_text(encoding="utf-8")
    write_skill(tmp_path / "skills", "look-once")
    for name, text in (
        ("torn", "---\ntitle: Torn\n"),
        ("half", "---\ntitle: H\n---\n"),
    ):
        (tmp_path / "skills" / f"{name}.md").write_text(text, encoding="utf-8")
    other = tmp_path / "other"
    write_skill(other, "count-twice")
    dispatch.add("more", shipping(type("More", (Plugin,), {"__doc__": "M."}), other))
    pinned = tmp_path / "contract.json"
    with pytest.raises(ValueError) as caught:
        update(dispatch, contract=pinned)
    assert str(caught.value).splitlines() == [
        "toy: skills/half.md: the header needs `summary: <one line>`",
        "toy: skills/half.md: the header needs `answers:` with one or more"
        " `- <question>` lines, the questions this skill answers",
        "toy: skills/torn.md: the header is not closed (a second line `---`)",
    ]
    assert index.read_text(encoding="utf-8") == before
    assert not (other / "index.json").exists() and not pinned.exists()
    # nor when a skill's file is not named in lower case
    (tmp_path / "skills" / "torn.md").unlink()
    (tmp_path / "skills" / "half.md").unlink()
    loud = write_skill(tmp_path / "skills", "Look-Thrice")
    with pytest.raises(ValueError) as caught:
        update(dispatch, contract=pinned)
    assert str(caught.value) == f"toy: skills/Look-Thrice.md: {NAME}"
    assert index.read_text(encoding="utf-8") == before
    assert not (other / "index.json").exists() and not pinned.exists()
    loud.unlink()
    # with the skills in order all of it is written
    assert update(dispatch, contract=pinned) == [
        f"wrote {index}",
        f"wrote {other / 'index.json'}",
        f"wrote {pinned}",
    ]
    assert problems(dispatch, contract=pinned) == []


def test_update_writes_the_contract_when_it_is_asked_to(tmp_path):
    dispatch = toy(go=action(GET)(look(GOOD)))
    assert update(dispatch) == []
    pinned = tmp_path / "tests" / "pinned" / "contract.json"
    assert update(dispatch, contract=pinned) == [f"wrote {pinned}"]
    text = pinned.read_text(encoding="utf-8")
    assert json.loads(text) == dispatch.registry.contract()
    assert text.startswith('{\n "skill/get": {\n') and text.endswith("}\n")
    assert update(dispatch, contract=pinned) == [f"unchanged {pinned}"]
    assert problems(dispatch, contract=pinned) == []


def test_update_empties_the_index_when_the_last_skill_is_gone(tmp_path, from_files):
    dispatch = with_skill(tmp_path)
    index = tmp_path / "skills" / "index.json"
    update(dispatch)
    (tmp_path / "skills" / "look-twice.md").unlink()
    assert problems(dispatch) == [f"toy: skills/index.json is out of date; {UPDATE}"]
    assert update(dispatch) == [f"wrote {index}"]
    assert index.read_text(encoding="utf-8") == '{\n "skills": {}\n}\n'
    assert problems(dispatch) == []
    # and where there never was a skill, none is written
    index.unlink()
    assert update(dispatch) == [] and not index.exists()
