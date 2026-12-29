"""The check, message by message."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from unittest.mock import ANY

import pytest
from pydantic import BaseModel, Field

from mcp_dispatch import (
    CREATE,
    GET,
    Dispatch,
    DispatchError,
    Help,
    Plugin,
    Registry,
    Tool,
    action,
    searches,
)
from mcp_dispatch import check as check_module
from mcp_dispatch.check import (
    MAX_DOC,
    MAX_SUMMARY,
    assert_host_contract,
    check_skill_retrieval,
    help_paths,
    integrity,
    nothing_found,
    plugins,
    problems,
    run_examples,
    run_problems,
    shown_calls,
    summary,
    text_problems,
    walk,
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
NAME = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md; rename the file"
)
UNPRINTED = (
    "toy/go: the docstring has a section `{name}:`, which help does not print; say"
    " it in the text above `Args:` or under `Returns:`"
)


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


@pytest.mark.parametrize(
    ("prefix", "documented"),
    [("times: How often, e.g. 2.\n    ", "times, thing"), ("", "thing")],
)
def test_arguments_must_be_documented_in_signature_order(prefix, documented):
    """Distinguish a missing optional parameter from an out-of-order entry."""

    def go(self: Any, call: Any, *, thing: str, times: int = 1) -> str:
        return thing * times

    go.__doc__ = GOOD.replace("thing: What", prefix + "thing: What").replace(
        EXAMPLE, 'get {"path": "toy/go", "thing": "coin", "times": 2}'
    )
    assert problems(toy(go=action(GET)(go))) == [
        ARGS.format(has=documented, signature="thing, times")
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


def test_a_skill_whose_header_cannot_be_read_is_a_problem(tmp_path):
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "look-twice.md").write_text(
        "---\ntitle: Look twice\n---\n", encoding="utf-8"
    )
    (skills / "torn.md").write_text("---\ntitle: Torn\n", encoding="utf-8")
    assert problems(toy(skills=skills, go=action(GET)(look(GOOD)))) == [
        "toy: skills/look-twice.md: the header needs `summary: <one line>`",
        "toy: skills/look-twice.md: the header needs `answers:` with one or more"
        " `- <question>` lines, the questions this skill answers",
        "toy: skills/torn.md: the header is not closed (a second line `---`)",
    ]


def test_a_skill_whose_file_is_not_named_in_lower_case_is_a_problem(tmp_path):
    dispatch = with_skill(tmp_path)
    assert problems(dispatch) == []
    skills = tmp_path / "skills"
    loud = write_skill(skills, "Keep-Stock", title="Keep the stock")
    # `skill/get` asks for a name in lower case: this one would never be found
    assert problems(dispatch) == [f"toy: skills/Keep-Stock.md: {NAME}"]
    loud.unlink()
    write_skill(skills, "keep-stock", title="Keep the stock")
    assert problems(dispatch) == []


def test_a_skill_with_an_example_that_is_not_a_call_is_a_problem(tmp_path):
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
def test_a_skill_with_an_example_that_is_refused_is_a_problem(tmp_path, call, refusal):
    dispatch = with_skill(tmp_path, f"First {EXAMPLE}, then {call}.")
    found = problems(dispatch)
    assert len(found) == 1
    assert found[0].startswith(
        f"toy: skills/look-twice.md: {call} is not a call that is accepted: "
    )
    assert refusal in found[0]


def test_every_refused_example_of_a_skill_is_a_problem_of_its_own(tmp_path):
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
def test_a_skill_with_an_example_that_asks_for_help_is_a_problem(tmp_path, path):
    dispatch = with_skill(tmp_path, f'Read get {{"path": "{path}"}} first.')
    assert problems(dispatch) == [
        f'toy: skills/look-twice.md: get {{"path": "{path}"}} asks for help; an'
        " example in a skill is a call that does something"
    ]


def test_the_check_reads_the_skill_files_as_they_are_when_it_runs(tmp_path, stock):
    dispatch = Dispatch()
    dispatch.add("stock", stock)
    assert problems(dispatch) == []
    skill = tmp_path / "reference" / "skills" / "keep-stock.md"
    text = skill.read_text(encoding="utf-8")
    # a header that changed is no problem: nothing was generated from it
    skill.write_text(text.replace("Keep the stock", "Hold the stock"), encoding="utf-8")
    assert problems(dispatch) == []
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


# --- the initial message --------------------------------------------------------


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


def test_the_problems_come_package_by_package_then_the_host(tmp_path):
    methods = {
        "show": action(GET)(look(GOOD.replace("toy/go", "toy/show"))),
        "go": action(GET)(look(GOOD.replace("Returns:\n    What was seen.\n", ""))),
        "find": searches()(find(FOUND.replace("Find things by a word.", ""))),
    }
    write_skill(tmp_path / "skills", "look-twice", body='get {"path": "toy/went"}')
    dispatch = toy(None, tmp_path / "skills", **methods)
    dispatch.add("more", type("More", (Plugin,), {}))
    dispatch.add_initial_message("x" * 2001)
    no_docstring = (
        ": the plugin class needs a docstring whose first line says what the"
        " package is for"
    )
    # a package's class, its methods by their names, its skills; then the host's
    assert problems(dispatch) == [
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


# --- the walk: every page of help, asked for as an assistant asks --------------


def walked() -> Dispatch:
    """The toy with an action of two arguments and a search."""

    def go(self: Any, call: Any, *, thing: str, times: int = 1) -> str:
        return thing

    go.__doc__ = GOOD.replace(
        'e.g. "coin".\n', 'e.g. "coin".\n    times: How often, e.g. 2.\n'
    )
    return toy(go=action(GET)(go), find=searches(["thing"])(find(FOUND)))


def test_the_check_asks_for_every_page_of_help_from_the_top_down():
    """Help walk covers root, search, search parameters, packages, actions and args."""
    registry = walked().registry
    assert help_paths(registry) == [
        "",
        "search",
        "search/q",
        "search/t",
        "skill/",
        "skill/get",
        "skill/get/name",
        "skill/list",
        "toy/",
        "toy/go",
        "toy/go/thing",
        "toy/go/times",
    ]
    # each is a page a call for help is answered with
    for path in help_paths(registry):
        assert isinstance(registry.resolve("get", {"path": f"{path}?"}), Help)
    assert walk(registry) == [] and problems(walked()) == []


def test_a_host_with_nothing_to_search_is_not_asked_for_the_help_of_the_search():
    registry = toy(go=action(GET)(look(GOOD))).registry
    assert "search" not in help_paths(registry)
    assert walk(registry) == []


def test_the_walk_goes_through_the_hosts_own_tool_that_reads():
    tools = [Tool("write", "Writes."), Tool("read", "Reads.", writes=False)]
    dispatch = Dispatch(tools)
    dispatch.add("toy", type("Toy", (Plugin,), {"go": action("read")(look(GOOD))}))
    assert dispatch.registry.read_tool == "read"
    assert walk(dispatch.registry) == []


def test_a_page_of_help_that_cannot_be_made_is_a_problem(monkeypatch):
    dispatch = walked()
    lines = Registry._action_lines

    def torn(self: Registry, page: Any, action: Any) -> None:
        if action.path == "toy/go":
            raise RuntimeError("the page tore")
        lines(self, page, action)

    monkeypatch.setattr(Registry, "_action_lines", torn)
    said = 'get {"path": "toy/go?"} cannot be answered: RuntimeError: the page tore'
    assert walk(dispatch.registry) == [said]
    # the other pages were asked for all the same, and the check has the line
    assert said in problems(dispatch)


def test_a_page_of_help_that_is_refused_or_empty_is_a_problem(monkeypatch):
    registry = walked().registry
    monkeypatch.setattr(check_module, "help_paths", lambda registry: ["toy/went"])
    assert walk(registry) == [
        'get {"path": "toy/went?"} is refused: toy has no action \'went\''
    ]
    monkeypatch.setattr(check_module, "help_paths", lambda registry: ["toy/go"])
    monkeypatch.setattr(Registry, "help", lambda self, path: " \n")
    assert walk(registry) == ['get {"path": "toy/go?"} is answered with no help']


# --- the texts of a host that name calls ----------------------------------------


def test_the_calls_a_host_names_in_its_own_texts_are_checked():
    dispatch = walked()
    registry = dispatch.registry
    good = {
        "the starter": f"Begin with {EXAMPLE}. Then {SOUGHT}.",
        # in a host's own text a call for help is a call to name
        "the first message": 'To see what there is: get {"path": "?"}',
    }
    assert text_problems(registry, good) == []
    assert problems(dispatch, texts=good) == []
    wrong = {
        "the starter": 'First get {"path": "toy/went"}, then get {"path": "toy/go"}.',
        "the first message": 'Look: get {"path": "toy/go", "thing": coin}',
    }
    assert text_problems(registry, wrong) == [
        'the starter: get {"path": "toy/went"} is not a call that is accepted: toy'
        " has no action 'went'",
        'the starter: get {"path": "toy/go"} is not a call that is accepted:'
        " toy/go: `thing` is missing",
        'the first message: the example `get {"path": "toy/go", "thing": coin}` is'
        " not JSON: Expecting value at `coin}`",
    ]
    # they come last, after what is wrong with the packages
    assert problems(dispatch, texts=wrong)[-3:] == text_problems(registry, wrong)
    assert text_problems(registry, {}) == []


# --- the check for a package's own tests ----------------------------------------


def test_a_package_hands_its_plugin_classes_to_the_check_and_needs_no_host(stock):
    assert integrity({"stock": stock}) == []
    rough = type("Rough", (Plugin,), {"go": action(GET)(look("Look."))})
    found = integrity({"stock": stock, "rough": rough})
    assert found[0] == (
        "rough: the plugin class needs a docstring whose first line says what the"
        " package is for"
    )
    assert all(line.startswith("rough") for line in found) and len(found) > 1


def test_the_check_of_a_package_is_never_passed_by_checking_nothing():
    with pytest.raises(ValueError) as caught:
        integrity({})
    assert str(caught.value) == (
        "no plugin was handed over, so nothing would be checked:"
        ' integrity({"<package>": <the plugin class>})'
    )


def test_a_package_written_for_a_host_with_tools_of_its_own_names_them():
    tools = [Tool("read", "Reads.", writes=False), Tool("write", "Writes.")]
    doc = GOOD.replace("get {", "read {")
    plugin = type(
        "Toy", (Plugin,), {"__doc__": "A toy.", "go": action("read")(look(doc))}
    )
    assert integrity({"toy": plugin}, tools=tools) == []
    # on the standard tools it is a plugin tagged for a tool that is not there
    with pytest.raises(ValueError, match="tagged for the tool 'read'"):
        integrity({"toy": plugin})


def test_a_package_hands_over_the_texts_it_ships_that_name_calls(stock):
    assert integrity({"stock": stock}, texts={"README": "No call."}) == []
    assert integrity(
        {"stock": stock}, texts={"README": 'Then get {"path": "stock/look"}.'}
    ) == [
        'README: get {"path": "stock/look"} is not a call that is accepted: stock'
        " has no action 'look'"
    ]


def test_the_check_of_a_package_loads_no_model(stock, monkeypatch):
    # the fixture of this suite fails any test that loads the real model; a
    # search without a kind in a skill is resolved by words
    text = 'Find it first: search {"q": "the last box of gloves"}'
    assert integrity({"stock": stock}, texts={"README": text}) == []


# --- every call that is shown to an assistant, run once -------------------------


@dataclass
class Bench:
    """What the host of the toys below hands to a call."""

    viewer: str
    seen: list[str] = field(default_factory=list)


class Closed(Exception):
    """A refusal of the host's own, which is no DispatchError."""


def bench_toy(skills: Path | None = None, **more: Callable[..., Any]) -> Dispatch:
    """The toy with an action that asks its host for the viewer."""

    def go(self: Any, viewer: str, *, thing: str) -> str:
        if thing == "<the thing>":
            raise DispatchError("NotFound", "no such thing")
        if thing == "door":
            raise Closed("the door is closed")
        return f"{viewer} saw {thing}"

    go.__doc__ = GOOD
    plugin = type(
        "Toy", (Plugin,), {"__doc__": "A toy.", "go": action(GET)(go), **more}
    )
    # by words: a run of the search for guides loads no model
    dispatch = Dispatch(skill_search="words")
    dispatch.add("toy", plugin if skills is None else shipping(plugin, skills))
    return dispatch


def test_the_calls_shown_to_an_assistant_are_the_examples_and_those_of_the_skills(
    tmp_path,
):
    write_skill(
        tmp_path / "skills",
        "look-twice",
        # one call the example shows already, one of its own, one twice
        body=f'{EXAMPLE}\nget {{"path": "toy/go", "thing": "cup"}}\n{EXAMPLE}\n',
    )
    dispatch = bench_toy(tmp_path / "skills", find=searches(["thing"])(find(FOUND)))
    assert shown_calls(dispatch.registry) == [
        # the built-in package that reads the skills comes first, by its name
        ("skill/get", "get", {"path": "skill/get", "name": "share-a-hub"}),
        ("skill/list", "get", {"path": "skill/list"}),
        ("skill: the search (search)", "search", {"t": "skill", "q": ANY}),
        ("toy/go", "get", {"path": "toy/go", "thing": "coin"}),
        ("toy: the search (find)", "search", {"q": "coin", "t": "thing"}),
        ("toy: skills/look-twice.md", "get", {"path": "toy/go", "thing": "cup"}),
    ]


def test_each_shown_call_is_run_once_with_what_the_test_hands_over(tmp_path):
    write_skill(
        tmp_path / "skills",
        "look-twice",
        body=f'{EXAMPLE}\nget {{"path": "toy/go", "thing": "cup"}}\n',
    )
    dispatch = bench_toy(tmp_path / "skills")
    bench = Bench("ada")
    made: list[int] = []

    def make() -> Bench:
        made.append(1)
        return bench

    assert run_problems(dispatch, make) == []
    # once for each call that is shown: the two of the skill package and its
    # search, the example of the toy and the call the skill adds to it
    assert len(made) == len(shown_calls(dispatch.registry)) == 5
    # and with it, the check of a package finds nothing
    plugin = type(dispatch.registry.packages["toy"].plugin)
    assert integrity({"toy": plugin}, call=lambda: bench) == []


def test_a_call_its_action_refuses_has_reached_the_function(tmp_path):
    # a blank names nothing that is there: the action says so, and that is no
    # problem of the function's
    write_skill(
        tmp_path / "skills",
        "look-twice",
        body='get {"path": "toy/go", "thing": "<the thing>"}\n'
        'get {"path": "toy/go", "thing": "door"}\n',
    )
    dispatch = bench_toy(tmp_path / "skills")
    make = lambda: Bench("ada")  # noqa: E731
    # the host's own refusal is one when the test says which it is
    assert run_problems(dispatch, make, refusals=(Closed,)) == []
    assert run_problems(dispatch, make) == [
        'toy: skills/look-twice.md: get {"path": "toy/go", "thing": "door"} raised'
        " Closed: the door is closed"
    ]


def test_a_function_that_asks_the_host_for_what_it_does_not_have_is_found_by_a_run():
    def go(self: Any, vieweer: str, *, thing: str) -> str:
        return thing

    go.__doc__ = GOOD
    dispatch = toy(go=action(GET)(go))
    # nothing that the check reads is wrong: only a run hands things over
    assert problems(dispatch) == []
    assert run_problems(dispatch, lambda: Bench("ada")) == [
        'toy/go: get {"path": "toy/go", "thing": "coin"} cannot be run: toy/go was'
        " written for another server: it needs `vieweer`, which a call here does"
        " not have"
    ]


def test_a_function_that_raises_is_found_by_a_run():
    def go(self: Any, call: Any, *, thing: str) -> str:
        return thing + call.suffix

    go.__doc__ = GOOD
    dispatch = toy(go=action(GET)(go))
    (said,) = run_problems(dispatch, lambda: Bench("ada"))
    assert said.startswith(
        'toy/go: get {"path": "toy/go", "thing": "coin"} raised AttributeError: '
    )
    # an answer that is no text is one more thing a run finds

    def five(self: Any, call: Any, *, thing: str) -> str:
        return 5  # type: ignore[return-value]

    five.__doc__ = GOOD
    dispatch = toy(go=action(GET)(five))
    assert run_problems(dispatch, lambda: None) == [
        'toy/go: get {"path": "toy/go", "thing": "coin"} raised TypeError: toy/go'
        " returned int"
    ]


def test_a_context_manager_is_entered_for_each_call_and_left_with_its_refusal(
    tmp_path,
):
    write_skill(
        tmp_path / "skills",
        "look-twice",
        body='get {"path": "toy/go", "thing": "<the thing>"}\n',
    )
    dispatch = bench_toy(tmp_path / "skills")
    events: list[str] = []

    @contextmanager
    def one() -> Iterator[Bench]:
        events.append("opened")
        try:
            yield Bench("ada")
        except DispatchError:
            # a host rolls its transaction back here
            events.append("rolled back")
            raise
        else:
            events.append("closed")

    assert run_problems(dispatch, one) == []
    assert events == [
        *("opened", "rolled back"),  # skill/get: its example names no guide here
        *("opened", "closed"),  # skill/list
        *("opened", "closed"),  # the search for guides
        *("opened", "closed"),  # toy/go, its example
        *("opened", "rolled back"),  # the call of the skill, with its blank
    ]


def test_without_a_call_the_check_of_a_package_runs_nothing(stock, store):
    ran: list[int] = []

    def make() -> Any:
        ran.append(1)
        return store

    assert integrity({"stock": stock}) == [] and ran == []
    assert integrity({"stock": stock}, call=make) == []
    assert len(ran) > 3
    # a host that hands nothing to a call hands `None`, and says so
    plugin = type(
        "Toy", (Plugin,), {"__doc__": "A toy.", "go": action(GET)(look(GOOD))}
    )
    assert integrity({"toy": plugin}, call=lambda: None) == []


class _MissingExample(BaseModel):
    item: str = Field(description="Item name.")
    flag: bool = Field(default=False, description="Toggle.")
    mode: Literal["a", "b"] = Field(default="a", description="Choice.")


class _WithExample(BaseModel):
    item: str = Field(description="Item name.", examples=["gloves"])
    note: str = Field(default="", description='Note, e.g. "urgent".')
    flag: bool = Field(default=False, description="Toggle.")


def test_typed_request_fields_require_examples_unless_fixed_or_boolean():
    """TypedAction models must supply Field examples or e.g. for open fields."""

    def bad(self: Any, call: Any, request: _MissingExample) -> str:
        """Inspect item.

        Returns:
            The item.

        Example:
            get {"path": "toy/bad", "item": "gloves"}
        """
        return request.item

    def good(self: Any, call: Any, request: _WithExample) -> str:
        """Inspect item.

        Returns:
            The item.

        Example:
            get {"path": "toy/good", "item": "gloves"}
        """
        return request.item

    found = problems(toy(bad=action(GET)(bad)))
    assert len(found) == 1 and "field `item`" in found[0] and "example" in found[0]
    assert problems(toy(good=action(GET)(good))) == []


def test_problems_scoped_pass_catches_hidden_skills_and_blanked_docs(
    tmp_path, monkeypatch
):
    """The allow-all scoped pass surfaces skills or docs silently dropped by Scope."""
    from mcp_dispatch import PackageFiles, package_file_plugin

    files_dir = tmp_path / "files" / "templates"
    files_dir.mkdir(parents=True)
    (files_dir / "calendar.json").write_text("{}", encoding="utf-8")
    write_skill(
        tmp_path / "skills",
        "use-cal",
        body='get {"path": "package-file/get", "id": "almanac/templates/calendar.json"}',
    )

    class Almanac(Plugin):
        """Seasonal defaults."""

        package_files = PackageFiles(tmp_path / "files")

        @classmethod
        def skills_dir(cls) -> Path:
            return tmp_path / "skills"

        @action(GET)
        def today(self, call: Any) -> str:
            """Read almanac/templates/calendar.json for today.

            Returns:
                Today's summary.

            Example:
                get {"path": "almanac/today"}
            """
            return "ok"

    dispatch = Dispatch(skill_search="words")
    dispatch.add("almanac", Almanac)
    dispatch.add("package-file", package_file_plugin(GET))
    found = problems(dispatch)
    # Regardless of whether Scope fixes package-file paths later, test the scoped pass directly
    # with an explicit redaction monkeypatch if Scope itself allows package-file paths.
    if not found:
        from mcp_dispatch import _scope

        orig = _scope.Scope._text
        monkeypatch.setattr(
            _scope.Scope,
            "_text",
            lambda self, text: "" if "calendar.json" in text else orig(self, text),
        )
        found = problems(dispatch)
    assert any("allow-all scope" in line for line in found)


def test_run_examples_reports_refusals_and_invalid_examples_when_strict(tmp_path):
    """Strict example execution flags parse errors, resolve failures, help calls and refusals."""
    write_skill(
        tmp_path / "skills",
        "look-twice",
        body='get {"path": "toy/go", "thing": "<the thing>"}\n'
        'get {"path": "toy/go", "thing": "door"}\n',
    )
    dispatch = bench_toy(tmp_path / "skills")
    make = lambda: Bench("ada")  # noqa: E731
    assert run_examples(dispatch, make, refusals=(Closed,), allow_refusals=True) == []
    strict = run_examples(dispatch, make, refusals=(Closed,), allow_refusals=False)
    assert len(strict) == 2
    assert any("was refused (NotFound)" in line for line in strict)
    assert any("was refused (Closed)" in line for line in strict)
    # Unparseable JSON, unresolved call, and help-only call are reported in strict mode
    bad_skill = tmp_path / "bad_skills"
    write_skill(
        bad_skill,
        "broken-json",
        body='get {"path": "toy/go", "thing": unquoted}',
    )
    bad_json_dispatch = bench_toy(bad_skill)
    assert any(
        "not JSON" in line
        for line in run_examples(bad_json_dispatch, make, allow_refusals=False)
    )
    bad_action = toy(go=action(GET)(look(GOOD.replace('"coin"', "unquoted"))))
    assert any(
        "not JSON" in line
        for line in run_examples(bad_action, make, allow_refusals=False)
    )
    typo_action = toy(go=action(GET)(look(GOOD.replace("get {", "gte {"))))
    assert any(
        "no recognized call" in line
        for line in run_examples(typo_action, make, allow_refusals=False)
    )
    bad_resolve = tmp_path / "bad_resolve"
    write_skill(
        bad_resolve,
        "broken-call",
        body='get {"path": "toy/missing"}\nget {"path": "toy/?"}\n',
    )
    bad_res_issues = run_examples(bench_toy(bad_resolve), make, allow_refusals=False)
    assert any("is not accepted" in line for line in bad_res_issues)
    assert any("asks for help" in line for line in bad_res_issues)
    # A clean plugin with concrete examples passes strict execution (ignoring built-in skill/get)
    clean = bench_toy()
    assert run_examples(clean, make, allow_refusals=False) == []


def test_check_skill_retrieval_verifies_answers_and_custom_queries(tmp_path):
    """Skill retrieval check ensures each skill ranks #1 for its own answers."""
    write_skill(
        tmp_path / "skills",
        "lend-book",
        title="Lend a book",
        summary="record who borrowed a book from the shelf",
        answers=["how do I lend a book?", "record a borrowed book"],
        body=EXAMPLE,
    )
    write_skill(
        tmp_path / "skills",
        "return-book",
        title="Return a book",
        summary="check a returned book back onto the shelf",
        answers=["how do I return a book?"],
        body=EXAMPLE,
    )
    dispatch = Dispatch(skill_search="words")
    plugin = shipping(
        type("Toy", (Plugin,), {"__doc__": "A toy.", "go": action(GET)(look(GOOD))}),
        tmp_path / "skills",
    )
    dispatch.add("toy", plugin)
    assert check_skill_retrieval(dispatch) == []
    assert check_skill_retrieval(dispatch, [("lend a book", "lend-book")]) == []
    misses = check_skill_retrieval(
        dispatch,
        [
            ("return a book", "lend-book"),
            ("lend a book", "nonexistent"),
            ("zzzzunmatched", "lend-book"),
        ],
    )
    assert len(misses) == 3
    assert "ranked 'return-book' #1" in misses[0]
    assert "not installed" in misses[1]
    assert "matched no skill" in misses[2]


def test_assert_host_contract_passes_valid_host_and_catches_violations(stock):
    """Consumer contract harness verifies visibility, batch preflight and outcomes."""
    from mcp_dispatch import Host, Outcome

    dispatch = Dispatch(skill_search="words")
    dispatch.add("stock", stock)
    dispatch.add(
        "secret",
        type(
            "Secret",
            (Plugin,),
            {
                "__doc__": "Hidden.",
                "go": action(GET)(look(GOOD.replace("toy/", "secret/"))),
            },
        ),
    )
    written: list[str] = []

    def make_host() -> Host:
        def visible(tool: str, path: str) -> bool:
            return not path.startswith("secret/")

        def run(bound: Any) -> Outcome:
            if bound.tool.writes:
                written.append(bound.action.path)
                return Outcome("committed", "ok", receipt="r1")
            return Outcome("read", "ok")

        return Host(visible, lambda _: None, run)

    assert_host_contract(dispatch, make_host)
    assert written == []  # preflight held the write when the batch had an invalid item

    @contextmanager
    def cm_host() -> Iterator[Host]:
        yield make_host()

    assert_host_contract(dispatch, cm_host)

    with pytest.raises(AssertionError, match="Host"):
        assert_host_contract(dispatch, lambda: object())  # type: ignore[return-value]

    async def async_auth(_bound: Any) -> None:
        return None

    with pytest.raises(AssertionError, match="synchronous Host callbacks"):
        assert_host_contract(
            dispatch,
            lambda: Host(
                lambda _t, _p: True,
                async_auth,
                lambda _b: Outcome("read", "ok"),
            ),
        )

    class AsyncCallable:
        async def __call__(self, _bound: Any) -> Outcome:
            return Outcome("read", "ok")

    with pytest.raises(AssertionError, match="synchronous Host callbacks"):
        assert_host_contract(
            dispatch,
            lambda: Host(lambda _t, _p: True, lambda _b: None, AsyncCallable()),
        )

    # Search-only host (no read actions) still exercises host.run via its search provider
    search_only = Dispatch(skill_search="words", builtin_skills=False)
    search_only.add(
        "finder",
        type(
            "Finder",
            (Plugin,),
            {"__doc__": "Search only.", "find": searches(["thing"])(find(FOUND))},
        ),
    )
    assert_host_contract(
        search_only,
        lambda: Host(
            lambda _t, _p: True,
            lambda _b: None,
            lambda b: Outcome("read", b.invoke(None)),
        ),
    )
    with pytest.raises(AssertionError, match=r"did not complete as read in host\.run"):
        assert_host_contract(
            search_only,
            lambda: Host(
                lambda _t, _p: True,
                lambda _b: None,
                lambda _b: (_ for _ in ()).throw(RuntimeError("boom")),
            ),
        )

    # Default Dispatch() with no installed skills must pass assert_host_contract (Fable N1)
    guideless = Dispatch(skill_search="words")
    guideless.add(
        "toy",
        type("Toy", (Plugin,), {"__doc__": "Plain.", "go": action(GET)(look(GOOD))}),
    )
    assert_host_contract(
        guideless,
        lambda: Host(
            lambda _t, _p: True,
            lambda _b: None,
            lambda b: Outcome("read", b.invoke(None)),
        ),
    )


def test_assert_host_contract_reports_leakage_and_raising_run(
    stock, tmp_path, monkeypatch
):
    """Contract harness fails on crashing host.run, hidden-action leaks, and broken batches."""
    from mcp_dispatch import Host, Outcome, _action_checks

    write_skill(
        tmp_path / "skills",
        "hidden-guide",
        body='get {"path": "secret/go", "thing": "coin"}',
    )
    dispatch = Dispatch(skill_search="words")
    dispatch.add("stock", stock)
    dispatch.add(
        "secret",
        shipping(
            type(
                "Secret",
                (Plugin,),
                {
                    "__doc__": "Hidden.",
                    "alpha": action(GET)(look(GOOD.replace("toy/go", "secret/alpha"))),
                    "go": action(GET)(look(GOOD.replace("toy/", "secret/"))),
                    "find": searches(["secret"])(
                        find(FOUND.replace('"thing"', '"secret"'))
                    ),
                },
            ),
            tmp_path / "skills",
        ),
    )

    def make_scoped_host() -> Host:
        def visible(tool: str, path: str) -> bool:
            return not path.startswith("secret/")

        def run(bound: Any) -> Outcome:
            try:
                out = bound.invoke(None) if bound.action.package == "skill" else "ok"
            except DispatchError as exc:
                return Outcome("refused", exc.render(), error=exc.code)
            if bound.tool.writes:
                return Outcome("committed", out, receipt="r1")
            return Outcome("read", out)

        return Host(visible, lambda _: None, run)

    assert_host_contract(dispatch, make_scoped_host)

    # A host whose run() unconditionally raises must fail assert_host_contract!
    def make_crashing_host() -> Host:
        def boom(_bound: Any) -> Outcome:
            raise RuntimeError("broken host")

        return Host(lambda _t, _p: True, lambda _: None, boom)

    with pytest.raises(AssertionError, match=r"did not complete as read in host\.run"):
        assert_host_contract(dispatch, make_crashing_host)

    # A host that refuses every call (never reaching host.run) must ALSO fail!
    def make_refusing_host() -> Host:
        def deny(_bound: Any) -> None:
            raise DispatchError("Forbidden", "no")

        return Host(
            lambda _t, _p: True,
            deny,
            lambda _b: Outcome("read", "ok"),
        )

    with pytest.raises(AssertionError, match=r"never reached host\.run"):
        assert_host_contract(dispatch, make_refusing_host)

    # A host whose run() refuses the harmless read must also fail!
    def make_run_refusing_host() -> Host:
        return Host(
            lambda _t, _p: True,
            lambda _b: None,
            lambda _b: Outcome("refused", error="Forbidden"),
        )

    with pytest.raises(AssertionError, match=r"did not complete as read in host\.run"):
        assert_host_contract(dispatch, make_run_refusing_host)

    # All actions AND searchers of hidden packages are checked for refusal
    checked: list[tuple[str, Any]] = []
    real_exec = dispatch.execute

    def spy_exec(tool: str, args: Any, *, host: Host) -> list[Outcome]:
        checked.append((tool, args))
        return real_exec(tool, args, host=host)

    monkeypatch.setattr(dispatch, "execute", spy_exec)
    assert_host_contract(dispatch, make_scoped_host)
    checked_paths = {
        args.get("path")
        for _, args in checked
        if isinstance(args, dict) and isinstance(args.get("path"), str)
    }
    assert "secret/alpha" in checked_paths and "secret/go" in checked_paths
    assert any(
        tool == "search" and isinstance(args, dict) and args.get("t") == "secret"
        for tool, args in checked
    )

    # Host whose execute violates read/write batch invariants fails contract
    broken = Host(
        visible=lambda tool, path: True,
        authorize=lambda _: None,
        run=lambda b: Outcome("read", "ok"),
    )
    monkeypatch.setattr(
        dispatch,
        "execute",
        lambda tool, args, *, host: [Outcome("refused", error="E")],
    )
    with pytest.raises(AssertionError, match="read batch partial-failure"):
        assert_host_contract(dispatch, lambda: broken)

    # Direct check of _scoped_action_problems / _scoped_package_problems
    pkg = dispatch.registry.package("stock")
    assert _action_checks._scoped_package_problems(pkg, None, set())
    act = pkg.actions["show"]
    assert _action_checks._scoped_action_problems(act, None, set())
    blank_act = type(act)(
        **{
            **act.__dict__,
            "doc": type(act.doc)(summary="", body="", args={}, returns="", example=""),
            "params": tuple(
                type(p)(p.name, p.adapter, p.default, "", p.typed) for p in act.params
            ),
        }
    )
    blank_issues = _action_checks._scoped_action_problems(act, blank_act, set())
    assert len(blank_issues) >= 3
