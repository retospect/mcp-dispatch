"""How long an action's docstring may be in the check, a limit the host sets."""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from mcp_dispatch import GET, Dispatch, Plugin, Registry, action
from mcp_dispatch.check import MAX_DOC, integrity, problems

GOOD = """Look at a thing.{more}

Args:
    thing: What to look at, e.g. "coin".

Returns:
    What was seen.

Example:
    get {{"path": "toy/go", "thing": "coin"}}
"""


def toy(characters: int) -> type[Plugin]:
    """A plugin whose one action has a docstring of this many characters."""

    def go(self: Any, call: Any, *, thing: str) -> str:
        return thing

    bare = len(inspect.cleandoc(GOOD.format(more="")))
    go.__doc__ = GOOD.format(more="\n\n" + "x" * (characters - bare - 2))
    assert len(inspect.getdoc(go) or "") == characters
    return type("Toy", (Plugin,), {"__doc__": "A toy.", "go": action(GET)(go)})


def said(characters: int, **host: Any) -> list[str]:
    dispatch = Dispatch(**host)
    dispatch.add("toy", toy(characters))
    return problems(dispatch)


def test_a_host_that_sets_no_limit_gets_the_librarys_own():
    assert Dispatch().registry.doc_limit is None
    assert said(MAX_DOC) == []
    assert said(MAX_DOC + 1) == [
        f"toy/go: the docstring is {MAX_DOC + 1} characters; at most {MAX_DOC}."
        " What an assistant needs only sometimes goes into a skill"
    ]


def test_a_host_can_accept_a_longer_docstring_and_refuse_one_past_its_limit():
    assert said(5_000, doc_limit=12_000) == []
    assert said(12_000, doc_limit=12_000) == []
    assert said(13_000, doc_limit=12_000) == [
        "toy/go: the docstring is 13000 characters; at most 12000."
        " What an assistant needs only sometimes goes into a skill"
    ]


def test_a_host_can_set_a_limit_below_the_librarys_own():
    assert said(1_000, doc_limit=800) == [
        "toy/go: the docstring is 1000 characters; at most 800."
        " What an assistant needs only sometimes goes into a skill"
    ]


def test_the_limit_of_one_host_does_not_change_the_librarys_default():
    assert said(5_000, doc_limit=12_000) == []
    assert len(said(5_000)) == 1
    assert MAX_DOC == 2000


def test_the_check_for_a_packages_own_tests_takes_the_limit_too():
    assert len(integrity({"toy": toy(5_000)})) == 1
    assert integrity({"toy": toy(5_000)}, doc_limit=12_000) == []


@pytest.mark.parametrize("limit", [0, -1])
def test_a_limit_that_is_no_number_of_characters_is_refused(limit):
    with pytest.raises(ValueError, match="doc_limit is a number of characters"):
        Registry(doc_limit=limit)
