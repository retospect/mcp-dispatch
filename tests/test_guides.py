"""The guides an assistant builds from: what they show is read as the library
reads it, and what they name is there."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from mcp_dispatch import GROUP, INITIAL_LIMIT, Bound, Registry, cli
from mcp_dispatch.check import MAX_DOC, MAX_SUMMARY
from mcp_dispatch.skills import STANDARD_NAMES, example_calls

README = Path(__file__).parent.parent / "README.md"
TEXTS = {
    "plugin": cli.guide("plugin"),
    "host": cli.guide("host"),
    "README": README.read_text(encoding="utf-8"),
}
#: a tool's name and an opening brace: what the library takes for an example call
CALL = re.compile(rf"\b(?:{'|'.join(STANDARD_NAMES)}) \{{")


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
    # as it is typed, not where a sentence begins with the library's name
    named = re.findall(r"(?:uv run |`)mcp-dispatch ([a-z]+)(?: (host)\b)?", TEXTS[name])
    assert named
    for command, which in named:
        if command == "guide":
            assert cli.guide(which or "plugin").startswith("# ")
        else:
            assert command in ("check", "update", "help")


def test_the_limits_and_the_names_the_guides_give_are_the_librarys():
    plugin, host = TEXTS["plugin"], TEXTS["host"]
    assert f"at most {MAX_SUMMARY} characters" in plugin
    assert f"At most {MAX_DOC} characters" in plugin
    assert f"a limit of {INITIAL_LIMIT} characters" in host
    assert f'[project.entry-points."{GROUP}"]' in plugin
    assert f'installed under "{GROUP}"' in host
    *first, last = (f"`{name}`" for name in Registry().tools)
    assert f"{', '.join(first)} and {last}" in plugin
