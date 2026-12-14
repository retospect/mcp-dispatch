"""Check tools, plugin names and guide files before registration."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from importlib.metadata import EntryPoint
from typing import Any

from mcp_dispatch import _skill_files as skill_files
from mcp_dispatch._guide import Skill
from mcp_dispatch._reflection import SEARCH_PATH, Package
from mcp_dispatch.errors import PluginError
from mcp_dispatch.tags import SEARCH, SEARCH_DESCRIPTION, Plugin, Tool, standard_tools

log = logging.getLogger("mcp_dispatch")

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")


def tools(
    tools: Sequence[Tool] | None, search: str | None
) -> tuple[dict[str, Tool], str]:
    by_name: dict[str, Tool] = {}
    for tool in standard_tools() if tools is None else tools:
        if not _NAME_RE.match(tool.name):
            raise ValueError(f"a tool name is lower case, a-z 0-9 _ -: {tool!r}")
        if tool.name == SEARCH:
            raise ValueError(
                f"{SEARCH!r} is the dispatcher's own tool; a host does not"
                " list it (its description: Registry(..., search=...))"
            )
        if tool.name in by_name:
            raise ValueError(f"the tool {tool.name!r} is listed twice")
        by_name[tool.name] = tool
    reading = [t.name for t in by_name.values() if not t.writes]
    if not reading:
        raise ValueError(
            "a host needs one tool that only reads (Tool(..., writes=False)):"
            " the skills are read through it"
        )
    #: the first tool that only reads
    read_tool = reading[0]
    by_name[SEARCH] = Tool(SEARCH, search or SEARCH_DESCRIPTION, writes=False)
    return by_name, read_tool


def plugin(
    name: str,
    plugin_cls: type[Plugin],
    packages: Mapping[str, Package],
    pending: Mapping[str, Any],
) -> Plugin:
    if not _NAME_RE.match(name):
        raise ValueError(f"a package name is lower case, a-z 0-9 _ -: {name!r}")
    if name in packages or name in pending:
        raise ValueError(f"package {name!r} is registered already")
    if name == SEARCH_PATH:
        raise ValueError(f"{SEARCH_PATH!r} is the search, not a package")
    if not (isinstance(plugin_cls, type) and issubclass(plugin_cls, Plugin)):
        raise TypeError(f"package {name!r}: {plugin_cls!r} is not a Plugin class")
    return plugin_cls()


def remember(
    ep: EntryPoint,
    packages: Mapping[str, Package],
    pending: dict[str, Any],
    found: dict[str, str],
) -> None:
    name = ep.name
    if found.get(name) == ep.value:
        return  # found before: looking twice adds nothing
    wrong = None
    if not _NAME_RE.match(name):
        wrong = f"a package name is lower case, a-z 0-9 _ -: {name!r}"
    elif name == SEARCH_PATH:
        wrong = f"{SEARCH_PATH!r} is the search, not a package"
    elif name in packages or name in found:
        wrong = f"package {name!r} is registered already"
    if wrong:
        raise PluginError(f"the plugin {name!r} ({ep.value}) cannot be loaded: {wrong}")
    pending[name] = ep
    found[name] = ep.value


def guides(
    package: Package,
    tools: Mapping[str, Tool],
    skills: Mapping[str, Skill],
    skill_problems: list[str],
) -> list[Skill]:
    name = package.name
    directory = package.skills_dir
    found: list[Skill] = []
    if directory is not None:
        found, problems = skill_files.scan(name, directory, tuple(tools))
        skill_problems += problems
        for problem in problems:
            log.warning("a skill is left out: %s", problem)
    for skill in found:
        if skill.name in skills:
            raise ValueError(
                f"package {name!r}: a skill called {skill.name!r} exists already"
                f" (from {skills[skill.name].package!r})"
            )
    return found
