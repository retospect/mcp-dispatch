"""The guides an assistant builds from: what they show is read as the library
reads it, and what they name is there."""

from __future__ import annotations

import ast
import importlib
import re
import shlex
import sys
import tomllib
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass
from importlib.metadata import EntryPoint
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import (
    GROUP,
    INITIAL_LIMIT,
    SKILL_SEARCH,
    Bound,
    Dispatch,
    DispatchError,
    Help,
    Plugin,
    Registry,
    cli,
)
from mcp_dispatch import command as commands
from mcp_dispatch import registry as registry_module
from mcp_dispatch._execution import local_host
from mcp_dispatch.check import MAX_DOC, MAX_SUMMARY, problems, summary
from mcp_dispatch.skills import STANDARD_NAMES, example_calls, split

README = Path(__file__).parent.parent / "README.md"
# Read the shipped text even in a source checkout where the package guide's
# generated rule index is absent. Installed catalogue tests cover that index.
TEXTS = {
    name: (files("mcp_dispatch") / "agent_instructions" / f"{name}.md").read_text(
        encoding="utf-8"
    )
    for name in cli.GUIDES
}
TEXTS["README"] = README.read_text(encoding="utf-8")
#: a tool's name and an opening brace: what the library takes for an example call
CALL = re.compile(rf"\b(?:{'|'.join(STANDARD_NAMES)}) \{{")
#: a fenced block: its language, what it holds
FENCE = re.compile(r"^```(\w*)\n(.*?)^```$", re.MULTILINE | re.DOTALL)
#: the plugin guide: what builds the plugin, the skill, the tests it suggests
THE_PLUGIN, _, FROM_THE_SKILLS = TEXTS["plugin"].partition("\n## 4. Skills\n")
THE_SKILL, _, THE_CHECK = FROM_THE_SKILLS.partition("\n## 5. ")


def fenced(text: str, language: str) -> list[str]:
    """What the fenced blocks of one language hold, in their order."""
    return [held for found, held in FENCE.findall(text) if found == language]


@pytest.mark.parametrize("name", list(TEXTS))
def test_every_example_call_in_a_guide_is_read_as_a_call(name):
    text = TEXTS[name]
    found = list(example_calls(text))
    assert len(found) == len(CALL.findall(text))
    for tool, arguments in found:
        assert tool in STANDARD_NAMES and isinstance(arguments, dict)
        if tool != "search":
            assert re.fullmatch(r"[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*", arguments["path"])
        else:
            assert isinstance(arguments["q"], str) and "path" not in arguments


def test_the_plugin_guide_shows_calls_through_every_kind_of_tool_it_explains():
    found = list(example_calls(TEXTS["plugin"]))
    assert {tool for tool, _ in found} == {"get", "create", "search"}
    paths = [arguments.get("path") for _, arguments in found]
    assert "shelf/add" in paths and "skill/get" in paths
    assert {"q": "lend a book", "t": "skill"} in [arguments for _, arguments in found]


def test_the_calls_a_guide_shows_for_the_skills_are_calls_a_host_accepts():
    registry = Registry()
    shown = [
        (tool, arguments)
        for text in TEXTS.values()
        for tool, arguments in example_calls(text)
        if arguments.get("t") == "skill"
        or arguments.get("path", "").startswith("skill/")
    ]
    assert len(shown) >= 3
    # also by a host on which no skill is installed
    for tool, arguments in shown:
        found = registry.resolve(tool, arguments)
        assert isinstance(found, Bound) and found.action.package == "skill"
        if tool == "search":
            assert found.run(None) == "No skills are installed here."


@pytest.mark.parametrize("name", list(TEXTS))
def test_every_command_a_guide_names_is_a_command(name):
    """Resolve the commands in all five guides and the README through the CLI."""
    # as it is typed, not where a sentence begins with the library's name
    named = re.findall(r"(?:uv run |`)mcp-dispatch ([\w-]+)(?: ([\w-]+))?", TEXTS[name])
    assert named
    for command, which in set(named):
        with pytest.raises(SystemExit) as result:
            cli.main([command, "--help"])
        assert result.value.code == 0
        if command == "guide":
            assert which in ("", "rule", *cli.GUIDES)
            if which not in ("rule", "package"):
                assert cli.guide(which or "plugin").startswith("# ")


def test_the_limits_and_the_names_the_guides_give_are_the_librarys():
    plugin, host = TEXTS["plugin"], TEXTS["host"]
    assert f"at most {MAX_SUMMARY} characters" in plugin
    assert f"At most {MAX_DOC} characters" in plugin
    assert f"a limit of {INITIAL_LIMIT} characters" in host
    assert f'[project.entry-points."{GROUP}"]' in plugin
    assert f'installed under "{GROUP}"' in host
    *first, last = (f"`{name}`" for name in Registry().tools)
    assert f"{', '.join(first)} and {last}" in plugin


# --- the plugin the plugin guide builds -----------------------------------------


@dataclass
class Built:
    """The project the plugin guide builds, with its files where it says."""

    root: Path
    package: str  # the name of the entry point the guide lists
    plugin: type[Plugin]
    skill: Path

    def checked(self) -> Dispatch:
        """A host that reads the skill files, with the plugin under its name."""
        dispatch = Dispatch(skill_search="words")
        dispatch.add(self.package, self.plugin)
        return dispatch


class Books:
    """What the guide's actions ask of their `call`, which is the host's: here
    a shelf kept in memory, whose first book gets the id of the guide's."""

    def __init__(self) -> None:
        self.shelf: dict[str, str] = {}
        self.lent: dict[str, str] = {}

    def add_book(self, title: str, author: str | None, state: str) -> str:
        book = f"b{12 + len(self.shelf)}"
        self.shelf[book] = f"{title}, {author or 'unknown'} ({state})"
        return book

    def has_book(self, book: str) -> bool:
        return book in self.shelf

    def lend_book(self, book: str, to: str) -> None:
        self.lent[book] = to

    def find_books(self, q: str) -> list[str]:
        return [
            f"{book} {said}" for book, said in self.shelf.items() if q in said.lower()
        ]


@pytest.fixture
def built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Built]:
    """The fenced blocks of the plugin guide, put where the guide says: its
    python blocks up to the skills as one module, the markdown block as the
    skill beside it, the entry point of its toml block in place of an
    installed one."""
    blocks = fenced(THE_PLUGIN, "python")
    (skill,) = fenced(THE_SKILL, "markdown")
    (listed,) = fenced(THE_PLUGIN, "toml")
    groups = tomllib.loads(listed)["project"]["entry-points"]
    points = [
        EntryPoint(name, value, group)
        for group, entries in groups.items()
        for name, value in entries.items()
    ]
    (point,) = points
    # the first block says where the module is, the prose where the skill is
    said = re.fullmatch(r"# (.+\.py)", blocks[0].splitlines()[0])
    assert said is not None
    module = tmp_path / said.group(1)
    imported = point.value.partition(":")[0]
    assert module.as_posix().endswith(f"/{imported.replace('.', '/')}.py")
    (where,) = re.findall(r"`(src/[\w/]+/skills/[\w-]+\.md)`", THE_SKILL)
    assert tmp_path / where == module.parent / "skills" / Path(where).name
    module.parent.mkdir(parents=True)
    module.write_text("\n".join(blocks), encoding="utf-8")
    (module.parent / "skills").mkdir()
    (tmp_path / where).write_text(skill, encoding="utf-8")
    monkeypatch.syspath_prepend(module.parents[imported.count(".")])
    monkeypatch.setattr(
        registry_module,
        "entry_points",
        lambda group: [point for point in points if point.group == group],
    )
    monkeypatch.chdir(tmp_path)
    try:
        yield Built(tmp_path, point.name, point.load(), tmp_path / where)
    finally:
        top = imported.partition(".")[0]
        for name in [name for name in sys.modules if name.partition(".")[0] == top]:
            del sys.modules[name]


def test_the_blocks_of_the_plugin_guide_make_the_plugin_its_entry_point_names(built):
    assert issubclass(built.plugin, Plugin)
    assert (built.package, built.plugin.__name__) == ("shelf", "Shelf")
    # listed under the group a host looks in unless it names its own
    (listed,) = fenced(THE_PLUGIN, "toml")
    assert list(tomllib.loads(listed)["project"]["entry-points"]) == [GROUP]
    assert Dispatch().find_plugins() == [built.package]
    # the skill is beside the module, where a plugin's skills are looked for
    assert built.plugin.skills_dir() == built.skill.parent
    assert built.skill.read_text(encoding="utf-8").startswith("---\n")


def test_the_plugin_of_the_plugin_guide_passes_the_check_as_it_is_written(built):
    dispatch = built.checked()
    # nothing is wrong with what the guide shows: its docstrings, its examples,
    # its skill; and nothing is to be written beside them
    assert problems(dispatch) == []
    assert [f.name for f in built.skill.parent.iterdir()] == [built.skill.name]
    # a running host reads the skill file and has the skill
    running = Dispatch()
    running.add(built.package, built.plugin)
    assert list(running.registry.skills) == [built.skill.stem]
    assert running.registry.skills[built.skill.stem].package == built.package


def test_the_paths_the_guides_name_are_the_actions_of_the_plugin_guides_plugin(built):
    """All guides use real paths from the example plugin."""
    found = built.checked().registry.resolve("get", {"path": f"{built.package}/?"})
    assert isinstance(found, Help)
    listed = re.findall(
        rf"^- ({built.package}/[a-z0-9_-]+): ", found.text, re.MULTILINE
    )
    named = {
        name: set(re.findall(rf"\b{built.package}/[a-z][a-z0-9_-]*", text))
        for name, text in TEXTS.items()
    }
    # the plugin guide names every action it builds and no path it does not build
    assert sorted(named["plugin"]) == sorted(listed) != []
    # and no other text names a path of that package that is not there
    assert all(paths <= set(listed) for paths in named.values())


def test_every_call_a_guide_shows_is_accepted_by_the_plugin_guides_plugin(built):
    """Exercise the optional host registration before resolving the examples from the guides."""
    dispatch = built.checked()
    # Enable the optional reader exactly as the host guide shows.
    (registration,) = [
        b for b in fenced(TEXTS["host"], "python") if "package_file_plugin" in b
    ]
    exec(registration, {"d": dispatch})
    registry = dispatch.registry
    shown = [call for text in TEXTS.values() for call in example_calls(text)]
    assert len(shown) >= 10
    for tool, arguments in shown:
        found = registry.resolve(tool, arguments)
        assert isinstance(found, Bound), (tool, arguments)
    # an assistant finds the skill and reads it with the two calls the guide gives
    header, body = split(built.skill.read_text(encoding="utf-8"))
    find = next(call for call in shown if call[1].get("t") == "skill")
    read = next(call for call in shown if call[1].get("path") == "skill/get")
    found = registry.resolve(*find)
    assert isinstance(found, Bound)
    assert found.run(None).splitlines()[0] == (
        f"- {built.skill.stem} ({built.package}): {header['title']}:"
        f" {header['summary']}"
    )
    found = registry.resolve(*read)
    assert isinstance(found, Bound) and found.run(None) == body


def test_the_skill_of_the_plugin_guide_can_be_followed_call_by_call(built):
    registry = built.checked().registry
    books = Books()

    def run(tool: str, arguments: dict[str, Any]) -> str:
        found = registry.resolve(tool, arguments)
        assert isinstance(found, Bound)
        return found.run(books)

    find, add, lend = example_calls(registry.skills[built.skill.stem].text)
    # 1. find the book: it is not there, and the search says so in words
    assert run(*find) and books.shelf == {}
    # 2. add it: the answer gives the id that the next call needs
    added = run(*add)
    (book,) = books.shelf
    assert book in added and book in run(*find)
    # 3. lend it, with that id in place of the blank
    tool, arguments = lend
    assert re.fullmatch("<.+>", arguments["book"])
    assert run(tool, {**arguments, "book": book})
    assert books.lent == {book: arguments["to"]}
    # with the blank left in, the action refuses, and its hint names a call
    # that the search takes as it is sent
    with pytest.raises(DispatchError) as caught:
        run(*lend)
    assert caught.value.code == "NotFound" and caught.value.hint is not None
    ((tool, arguments),) = registry.example_calls(caught.value.hint)
    assert tool == "search" and run(tool, arguments)
    # the examples of the docstrings run as they stand
    for action in registry.packages[built.package].actions.values():
        ((tool, arguments),) = registry.example_calls(action.doc.example)
        assert run(tool, arguments)
    search = registry.packages[built.package].search
    ((tool, arguments),) = registry.example_calls(search.doc.example)
    assert run(tool, arguments)


def test_the_test_the_plugin_guide_suggests_for_an_action_runs_as_it_is_written(built):
    calls, _ = fenced(THE_CHECK, "python")
    names: dict[str, Any] = {}
    exec(compile(calls, "plugin.md", "exec"), names)
    # it imported the guide's plugin, resolved the call and ran it
    assert names["Shelf"] is built.plugin
    found = names["found"]
    assert isinstance(found, Bound)
    assert found.action.package == built.package
    assert found.params == {"title": "Dune", "author": None, "state": "used"}
    assert found.supplied == {"title"}
    *_, last = ast.parse(calls).body
    assert isinstance(last, ast.Assert)


def test_the_test_the_plugin_guide_suggests_for_the_check_keeps_it_in_the_suite(
    built, monkeypatch
):
    _, keeps = fenced(THE_CHECK, "python")
    names: dict[str, Any] = {}
    exec(compile(keeps, "plugin.md", "exec"), names)
    (test,) = (found for name, found in names.items() if name.startswith("test_"))
    assert test() is None
    # it reads the skill files as they are: a change to a header is no problem,
    # an example call that no action accepts is one
    text = built.skill.read_text(encoding="utf-8")
    built.skill.write_text(text.replace("title: ", "title: How to: "), encoding="utf-8")
    assert test() is None
    built.skill.write_text(text.replace("shelf/lend", "shelf/loan"), encoding="utf-8")
    with pytest.raises(AssertionError):
        test()
    built.skill.write_text(text, encoding="utf-8")
    assert test() is None
    # and where the entry point is not listed, it says so
    monkeypatch.setattr(registry_module, "entry_points", lambda group: [])
    with pytest.raises(AssertionError) as caught:
        test()
    assert str(caught.value) == "no plugin was found: is its entry point listed?"


def test_the_commands_the_plugin_guide_shows_run_on_its_plugin(built, capsys):
    (shown,) = fenced(THE_CHECK, "")
    commands = [shlex.split(line, comments=True) for line in shown.splitlines()]
    assert all(command[:3] == ["uv", "run", "mcp-dispatch"] for command in commands)
    check, package, action = (command[3:] for command in commands)
    assert check == ["check"]
    dispatch = built.checked()

    def said(arguments: list[str]) -> list[str]:
        assert cli.main(arguments) == 0, arguments
        out, err = capsys.readouterr()
        assert err == ""
        return out.splitlines()

    assert said(check) == [summary(dispatch)]
    assert summary(dispatch).startswith("ok: 1 package, ")
    # `help --exact` prints what the path with a question mark answers
    for command in (package, action):
        assert command[:2] == ["help", "--exact"]
        assert command[2].startswith(f"{built.package}/")
        found = dispatch.registry.resolve("get", {"path": f"{command[2]}?"})
        assert isinstance(found, Help) and said(command) == found.text.splitlines()


def test_the_host_of_the_host_guide_is_the_one_the_command_line_looks_at(built, capsys):
    host, *_ = fenced(TEXTS["host"], "python")
    settings, *_ = fenced(TEXTS["host"], "toml")
    said = re.fullmatch(r"# (.+\.py)", host.splitlines()[0])
    assert said is not None
    (built.root / said.group(1)).write_text(host, encoding="utf-8")
    (built.root / "pyproject.toml").write_text(settings, encoding="utf-8")
    importlib.invalidate_caches()
    named = cli.settings()["host"]
    assert said.group(1).endswith(f"{named.partition(':')[0].replace('.', '/')}.py")
    # check and help look at this host, which finds the plugin itself
    dispatch = cli.load(named, GROUP)
    assert sorted(dispatch.registry.packages) == [built.package, "skill"]
    assert dispatch.initial_message.endswith(SKILL_SEARCH)
    assert f"(the initial message {len(dispatch.initial_message)}, " in summary(
        dispatch
    )
    assert cli.main(["check"]) == 0
    assert capsys.readouterr().out.splitlines() == [summary(dispatch)]
    assert cli.main(["help", "--exact", f"{built.package}/"]) == 0
    assert capsys.readouterr().out == dispatch.registry.help(built.package) + "\n"
    # and it serves: what it was told to say first is what an assistant is told
    server = dispatch.server("bookshelf")
    assert server.instructions == dispatch.initial_message


def test_the_group_the_host_guide_names_is_a_setting_the_command_line_reads(
    tmp_path, monkeypatch, capsys
):
    # for a project without a host of its own: one line in the same table
    (line,) = re.findall(r'`(group = "[^"`]+")`', TEXTS["host"])
    (tmp_path / "pyproject.toml").write_text(
        f"[tool.mcp-dispatch]\n{line}\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    asked: list[str] = []

    def entry_points(group: str) -> list[EntryPoint]:
        asked.append(group)
        return []

    monkeypatch.setattr(registry_module, "entry_points", entry_points)
    group = cli.settings()["group"]
    assert cli.main(["check"]) == 1
    assert asked == [group]
    assert f'[project.entry-points."{group}"]' in capsys.readouterr().out
    # it is the group the guide gives a host of its own
    assert f'Dispatch(group="{group}")' in TEXTS["host"]


def test_the_calls_the_host_guide_types_are_calls_the_guides_plugin_answers(built):
    """The local adapter confirms each example after its context exits."""
    typed = [
        shlex.split(line)[4:]
        for line in TEXTS["host"].splitlines()
        if line.startswith("uv run mcp-dispatch call ")
    ]
    assert len(typed) == 3
    registry, books = built.checked().registry, Books()
    for tool, *words in typed:
        said, well = commands.outcome(
            registry,
            tool,
            commands.arguments(words),
            host=local_host(lambda: nullcontext(books)),
        )
        assert well, said
    # the two that add a book did, the one with its author as it was quoted
    assert list(books.shelf.values()) == [
        "Dune, Frank Herbert (used)",
        "Dune, unknown (used)",
    ]
