"""A host in a few lines: its tools, its plugins, what it tells an assistant
first."""

from __future__ import annotations

import json
import sys
from typing import Any

import pytest

from mcp_dispatch import (
    GET,
    GROUP,
    INITIAL_LIMIT,
    SKILL_SEARCH,
    Bound,
    Dispatch,
    Plugin,
    PluginError,
    Tool,
    action,
    mcp_tools,
    standard_tools,
)
from mcp_dispatch import registry as registry_module
from mcp_dispatch.check import problems, update
from mcp_dispatch.tags import SEARCH_DESCRIPTION
from tests.helpers import Point, shipping, write_skill


class Shelf(Plugin):
    """Books on a shelf."""

    @action(GET)
    def show(self, call: Any, *, book: str) -> str:
        """Show a book.

        Args:
            book: The book's id, e.g. "b1".
        """
        return f"showing {book}"


class Attic(Plugin):
    """What nobody reads any more."""


def installed(monkeypatch: pytest.MonkeyPatch, groups: dict[str, list]) -> list[str]:
    """Install these entry points, by group; returns the groups asked for."""
    asked: list[str] = []

    def entry_points(group: str) -> list[Point]:
        asked.append(group)
        return groups.get(group, [])

    monkeypatch.setattr(registry_module, "entry_points", entry_points)
    return asked


# --- the tools and the plugins --------------------------------------------------


def test_a_host_has_the_standard_tools_and_nothing_to_say_unless_it_is_told():
    dispatch = Dispatch()
    tools = dispatch.registry.tools
    assert list(tools) == ["get", "create", "destroy", "share", "search"]
    assert tools["search"].description == SEARCH_DESCRIPTION
    assert dispatch.group == GROUP == "mcp_dispatch.plugins"
    assert dispatch.initial_limit == INITIAL_LIMIT == 2000
    assert dispatch.initial_message == ""
    # nothing is installed but the package that reads the skills, and no skill
    assert list(dispatch.registry.packages) == ["skill"]
    assert dispatch.registry.skills == {}
    assert dispatch.registry.skills_from == "index"


def test_a_host_names_its_own_tools_and_says_the_search_in_its_own_words():
    tools = [Tool("read", "Reads.", writes=False), Tool("write", "Writes.")]
    dispatch = Dispatch(tools, search="Search the shelf.", initial_limit=500)
    assert list(dispatch.registry.tools) == ["read", "write", "search"]
    assert dispatch.registry.tools["search"].description == "Search the shelf."
    assert dispatch.registry.read_tool == "read"
    assert dispatch.initial_limit == 500
    told = Dispatch(standard_tools({"get": "Read the shelf."}))
    assert told.registry.tools["get"].description == "Read the shelf."
    assert list(told.registry.tools) == ["get", "create", "destroy", "share", "search"]
    with pytest.raises(ValueError, match="one tool that only reads"):
        Dispatch([Tool("write", "Writes.")])


def test_a_plugin_is_added_by_hand_under_the_name_of_its_package():
    dispatch = Dispatch()
    dispatch.add("shelf", Shelf)
    assert sorted(dispatch.registry.packages) == ["shelf", "skill"]
    plugin = dispatch.registry.packages["shelf"].plugin
    assert isinstance(plugin, Shelf) and plugin.registry is dispatch.registry
    found = dispatch.registry.resolve("get", {"path": "shelf/show", "book": "b1"})
    assert isinstance(found, Bound) and found.run(None) == "showing b1"
    # the same class under another name is another package
    dispatch.add("cellar", Shelf)
    found = dispatch.registry.resolve("get", {"path": "cellar/show", "book": "b2"})
    assert isinstance(found, Bound) and found.run(None) == "showing b2"
    with pytest.raises(ValueError, match="package 'shelf' is registered already"):
        dispatch.add("shelf", Attic)
    with pytest.raises(TypeError, match="not a Plugin class"):
        dispatch.add("thing", dict)


def test_find_plugins_adds_what_is_installed_and_returns_the_new_names(monkeypatch):
    installed(monkeypatch, {GROUP: [Point("shelf", Shelf), Point("attic", Attic)]})
    dispatch = Dispatch()
    dispatch.add("by-hand", Attic)
    assert dispatch.find_plugins() == ["attic", "shelf"]
    assert sorted(dispatch.registry.packages) == ["attic", "by-hand", "shelf", "skill"]
    assert isinstance(dispatch.registry.packages["shelf"].plugin, Shelf)
    installed(monkeypatch, {})
    assert Dispatch().find_plugins() == []


def test_find_plugins_looks_in_the_group_the_host_names(monkeypatch):
    groups = {
        GROUP: [Point("shelf", Shelf)],
        "lab.plugins": [Point("attic", Attic)],
    }
    asked = installed(monkeypatch, groups)
    assert Dispatch().find_plugins() == ["shelf"]
    assert Dispatch(group="lab.plugins").find_plugins() == ["attic"]
    assert Dispatch(group="nobody.plugins").find_plugins() == []
    assert asked == ["mcp_dispatch.plugins", "lab.plugins", "nobody.plugins"]


def test_a_plugin_that_cannot_be_loaded_stops_find_plugins(monkeypatch):
    missing = ImportError("No module named 'attic'")
    installed(monkeypatch, {GROUP: [Point("shelf", Shelf), Point("attic", missing)]})
    with pytest.raises(PluginError) as caught:
        Dispatch().find_plugins()
    assert str(caught.value) == (
        "the plugin 'attic' (attic:Plugin) cannot be loaded: No module named 'attic'"
    )
    # as does one tagged for a tool this host does not have
    installed(monkeypatch, {GROUP: [Point("shelf", Shelf)]})
    with pytest.raises(PluginError) as caught:
        Dispatch([Tool("read", "Reads.", writes=False)]).find_plugins()
    assert str(caught.value) == (
        "the plugin 'shelf' (shelf:Plugin) cannot be loaded: shelf/show is tagged"
        " for the tool 'get', which this host does not have; its tools are read"
    )


def test_looking_for_the_plugins_a_second_time_finds_nothing_new(monkeypatch):
    points = [Point("shelf", Shelf)]
    installed(monkeypatch, {GROUP: points})
    dispatch = Dispatch()
    assert dispatch.find_plugins() == ["shelf"]
    shelf = dispatch.registry.packages["shelf"]
    assert dispatch.find_plugins() == []
    assert dispatch.registry.packages["shelf"] is shelf
    # what was installed since is found, once
    points.append(Point("attic", Attic))
    assert dispatch.find_plugins() == ["attic"]
    assert dispatch.find_plugins() == []
    assert sorted(dispatch.registry.packages) == ["attic", "shelf", "skill"]


def test_an_entry_point_whose_name_another_class_has_taken_stops_find_plugins(
    monkeypatch,
):
    installed(monkeypatch, {GROUP: [Point("shelf", Shelf)]})
    dispatch = Dispatch()
    dispatch.add("shelf", Attic)
    with pytest.raises(PluginError) as caught:
        dispatch.find_plugins()
    assert str(caught.value) == (
        "the plugin 'shelf' (shelf:Plugin) cannot be loaded: package 'shelf' is"
        " registered already"
    )
    assert isinstance(dispatch.registry.packages["shelf"].plugin, Attic)


# --- the initial message --------------------------------------------------------


def test_the_initial_message_is_its_parts_in_the_order_added_a_blank_line_between():
    dispatch = Dispatch()
    dispatch.add_initial_message("  You keep the lab's bookshelf.\n")
    dispatch.add_initial_message(SKILL_SEARCH)
    dispatch.add_initial_message("Two\nlines.\n\n")
    assert dispatch.initial_message == (
        f"You keep the lab's bookshelf.\n\n{SKILL_SEARCH}\n\nTwo\nlines."
    )


@pytest.mark.parametrize("text", ["", "   ", "\n\t\n"])
def test_a_part_of_the_initial_message_without_text_is_refused(text):
    dispatch = Dispatch()
    dispatch.add_initial_message("You keep the lab's bookshelf.")
    with pytest.raises(ValueError) as caught:
        dispatch.add_initial_message(text)
    assert str(caught.value) == "a part of the initial message has no text"
    assert dispatch.initial_message == "You keep the lab's bookshelf."


def test_an_initial_message_over_the_limit_is_refused_with_its_size_and_the_limit():
    dispatch = Dispatch()
    dispatch.add_initial_message("x" * 1500)
    dispatch.add_initial_message("y" * 498)
    assert len(dispatch.initial_message) == 2000
    dispatch.add_initial_message("z")
    with pytest.raises(ValueError) as caught:
        dispatch.initial_message  # noqa: B018
    assert str(caught.value) == (
        "the initial message is 2003 characters; the limit is 2000. An assistant"
        " reads it in every conversation: move what is not needed at once into a"
        " skill, or raise the limit with Dispatch(initial_limit=...)"
    )


def test_the_limit_of_the_initial_message_is_the_hosts_to_set_or_to_lift():
    small = Dispatch(initial_limit=10)
    small.add_initial_message("x" * 10)
    assert small.initial_message == "x" * 10
    small.add_initial_message("y")
    with pytest.raises(ValueError, match="is 13 characters; the limit is 10\\."):
        small.initial_message  # noqa: B018
    free = Dispatch(initial_limit=None)
    free.add_initial_message("x" * 50_000)
    assert len(free.initial_message) == 50_000


# --- the skills -----------------------------------------------------------------


def test_a_host_reads_its_skills_from_the_index_unless_it_is_told_the_files(tmp_path):
    directory = tmp_path / "skills"
    index = directory / "index.json"
    write_skill(directory, "lend-a-book")
    # a running host stops at the start when the index is missing
    for running in (Dispatch(), Dispatch(skills_from="index")):
        assert running.registry.skills_from == "index"
        with pytest.raises(ValueError) as caught:
            running.add("attic", shipping(Attic, directory))
        assert str(caught.value) == (
            f"package 'attic': {index} is missing; run `mcp-dispatch update`"
        )
    # one that reads the files starts, and the check has the line
    dispatch = Dispatch(skills_from="files")
    assert dispatch.registry.skills_from == "files"
    dispatch.add("attic", shipping(Attic, directory))
    assert list(dispatch.registry.skills) == ["lend-a-book"]
    assert problems(dispatch) == [
        "attic: skills/index.json is missing; run `mcp-dispatch update`"
    ]
    assert update(dispatch) == [f"wrote {index}"]
    assert problems(dispatch) == []


@pytest.mark.parametrize("source", ["file", "Index", "skills/", ""])
def test_a_host_reads_its_skills_from_the_index_or_the_files_and_nowhere_else(source):
    # a slip in the word would otherwise read the index and say nothing
    with pytest.raises(ValueError) as caught:
        Dispatch(skills_from=source)
    assert str(caught.value) == f'skills_from is "index" or "files", not {source!r}'


def test_a_host_that_reads_the_skill_files_starts_with_a_stale_index(tmp_path):
    directory = tmp_path / "skills"
    write_skill(directory, "lend-a-book")
    first = Dispatch(skills_from="files")
    first.add("attic", shipping(Attic, directory))
    update(first)
    write_skill(directory, "return-a-book")
    with pytest.raises(
        ValueError, match=r"is out of date \(not in it: return-a-book\)"
    ):
        Dispatch().add("attic", shipping(Attic, directory))
    dispatch = Dispatch(skills_from="files")
    dispatch.add("attic", shipping(Attic, directory))
    assert list(dispatch.registry.skills) == ["lend-a-book", "return-a-book"]
    assert problems(dispatch) == [
        "attic: skills/index.json is out of date; run `mcp-dispatch update`"
    ]


def test_the_text_of_a_skill_can_be_a_part_of_the_initial_message(stock):
    dispatch = Dispatch()
    dispatch.add("stock", stock)
    text = dispatch.skill("keep-stock")
    assert text.startswith("# Keep the stock up to date\n\n1. Find the item")
    assert text.endswith('"count": 11}')
    assert "---" not in text and "answers:" not in text
    dispatch.add_initial_message(text)
    assert dispatch.initial_message == text


def test_a_skill_is_asked_for_by_its_name_in_any_case_and_with_space_around_it(stock):
    dispatch = Dispatch()
    dispatch.add("stock", stock)
    text = dispatch.skill("keep-stock")
    assert dispatch.skill(" Keep-Stock\n") == dispatch.skill("KEEP-STOCK") == text
    # as the action that reads a skill takes a name
    found = dispatch.registry.resolve(
        "get", {"path": "skill/get", "name": " Keep-Stock\n"}
    )
    assert isinstance(found, Bound) and found.run(None) == text
    # a name that is not there is named as it was asked for
    with pytest.raises(ValueError) as caught:
        dispatch.skill(" Lend-A-Book ")
    assert str(caught.value) == (
        "no skill is called ' Lend-A-Book '; installed: keep-stock"
    )


def test_a_skill_that_is_not_installed_is_refused_with_those_that_are(stock):
    dispatch = Dispatch()
    with pytest.raises(ValueError) as caught:
        dispatch.skill("keep-stock")
    assert str(caught.value) == "no skill is called 'keep-stock'; installed: none"
    dispatch.add("stock", stock)
    with pytest.raises(ValueError) as caught:
        dispatch.skill("lend-a-book")
    assert str(caught.value) == (
        "no skill is called 'lend-a-book'; installed: keep-stock"
    )


def test_a_host_can_ask_for_the_skills_that_fit_a_task(stock):
    dispatch = Dispatch(skill_search="words")
    assert dispatch.best_skills("a delivery arrived") == []
    dispatch.add("stock", stock)
    assert dispatch.best_skills("a delivery arrived") == [
        dispatch.registry.skills["keep-stock"]
    ]
    assert dispatch.best_skills("lend a book") == []
    assert dispatch.best_skills("a delivery arrived", limit=0) == []


def test_an_action_can_pick_the_skills_that_fit_its_caller(stock):
    class Desk(Plugin):
        """Where a conversation starts."""

        @action(GET)
        def start(self, call: Any) -> str:
            """Say what this caller will need."""
            found = self.registry.best_skills(f"{call} counts the gloves", limit=2)
            return ", ".join(skill.name for skill in found) or "nothing"

    dispatch = Dispatch(skill_search="words")
    dispatch.add("desk", Desk)
    start = dispatch.registry.resolve("get", {"path": "desk/start"})
    assert isinstance(start, Bound) and start.run("mira") == "nothing"
    dispatch.add("stock", stock)
    assert start.run("mira") == "keep-stock"


def test_the_skill_search_of_an_initial_message_is_a_search_that_is_accepted(stock):
    assert "`search` with {" in SKILL_SEARCH
    arguments, _ = json.JSONDecoder().raw_decode(SKILL_SEARCH, SKILL_SEARCH.index("{"))
    assert arguments == {"q": "<the task in your own words>", "t": "skill"}
    dispatch = Dispatch(skill_search="words")
    dispatch.add("stock", stock)
    filled = {**arguments, "q": "a delivery arrived"}
    found = dispatch.registry.resolve("search", filled)
    assert isinstance(found, Bound)
    assert (found.action.package, found.params) == ("skill", filled)
    assert found.run(None).startswith("- keep-stock (stock): Keep the stock up to date")


# --- what is read before the first call -----------------------------------------


def test_first_read_sizes_the_initial_message_and_each_tool_as_a_client_lists_them():
    dispatch = Dispatch()
    sizes = dispatch.first_read()
    assert list(sizes) == [
        "initial message",
        "get",
        "search",
        "create",
        "destroy",
        "share",
    ]
    assert sizes["initial message"] == 0
    for tool in dispatch.registry.tools.values():
        schema = json.dumps(mcp_tools.schema(tool), ensure_ascii=False)
        assert sizes[tool.name] == len(tool.description) + len(schema) > 0
    # fewer words, fewer characters
    own = Dispatch(standard_tools({"get": "Read."}), search="Search.").first_read()
    assert own["get"] < sizes["get"] and own["search"] < sizes["search"]
    assert own["create"] == sizes["create"]
    tools = [Tool("read", "Reads.", writes=False), Tool("write", "Writes.")]
    assert list(Dispatch(tools).first_read()) == [
        "initial message",
        "read",
        "search",
        "write",
    ]


def test_first_read_sizes_the_initial_message_as_it_will_be_sent():
    dispatch = Dispatch()
    dispatch.add_initial_message("You keep the lab's bookshelf.")
    dispatch.add_initial_message(SKILL_SEARCH)
    assert dispatch.first_read()["initial message"] == len(dispatch.initial_message)
    # one that is over the limit is sized all the same, for the check to say so
    dispatch.add_initial_message("x" * 3000)
    assert dispatch.first_read()["initial message"] == (
        len("You keep the lab's bookshelf.") + len(SKILL_SEARCH) + 3000 + 4
    )


# --- the server -----------------------------------------------------------------


def test_serving_without_the_mcp_extra_says_what_to_install(monkeypatch):
    # as where only mcp-dispatch is installed: `import mcp` fails
    monkeypatch.setitem(sys.modules, "mcp", None)
    dispatch = Dispatch()
    dispatch.add("shelf", Shelf)
    for serve in (
        lambda: dispatch.server("bookshelf"),
        lambda: dispatch.mount(None, None),
    ):
        with pytest.raises(ImportError) as caught:
            serve()
        assert str(caught.value) == (
            'serving needs the MCP SDK: install "mcp-dispatch[mcp]"'
        )
        assert isinstance(caught.value.__cause__, ImportError)
    # what serves nothing needs no SDK: a plugin's host is checked without it
    assert dispatch.first_read()["initial message"] == 0
    found = dispatch.registry.resolve("get", {"path": "shelf/show", "book": "b1"})
    assert isinstance(found, Bound) and found.run(None) == "showing b1"
