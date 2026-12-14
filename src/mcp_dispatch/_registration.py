"""Check tools, plugin names and guide files before registration."""

from __future__ import annotations

import inspect
import logging
import re
import threading
from collections.abc import Callable, Container, Iterable, Mapping, Sequence
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

from mcp_dispatch import _skill_files as skill_files
from mcp_dispatch._guide import Skill
from mcp_dispatch._package_files import FileDirectory, PackageFiles
from mcp_dispatch._reflection import SEARCH_PATH
from mcp_dispatch._tags import SEARCH, SEARCH_DESCRIPTION, Tool, standard_tools
from mcp_dispatch.errors import PluginError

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


def plugin_name(
    name: str,
    packages: Container[str],
    pending: Container[str],
) -> None:
    if not _NAME_RE.match(name):
        raise ValueError(f"a package name is lower case, a-z 0-9 _ -: {name!r}")
    if name in packages or name in pending:
        raise ValueError(f"package {name!r} is registered already")
    if name == SEARCH_PATH:
        raise ValueError(f"{SEARCH_PATH!r} is the search, not a package")


class EntryPoints:
    """Keep discovered names visible while a plugin is loading or unavailable."""

    def __init__(self) -> None:
        self.found: dict[str, str] = {}
        self.pending: dict[str, EntryPoint] = {}
        self._lock = threading.RLock()

    def discover(self, entries: Iterable[EntryPoint], packages: Container[str]) -> None:
        for ep in sorted(entries, key=lambda e: e.name):
            name = ep.name
            if self.found.get(name) == ep.value:
                continue
            try:
                plugin_name(name, packages, self.found)
            except ValueError as exc:
                raise PluginError(
                    f"the plugin {name!r} ({ep.value}) cannot be loaded: {exc}"
                ) from exc
            self.pending[name] = ep
            self.found[name] = ep.value

    def load(
        self,
        register: Callable[[str, Any], object],
        unavailable: dict[str, str],
        name: str | None = None,
    ) -> None:
        """Wait for an in-flight plugin even after its pending entry was claimed."""
        with self._lock:
            for key in sorted(self.pending) if name is None else [name]:
                ep = self.pending.pop(key, None)
                if ep is None:
                    continue
                try:
                    register(key, ep.load())
                except Exception as exc:
                    said = f"the plugin {key!r} ({ep.value}) cannot be loaded: {exc}"
                    unavailable[key] = said
                    log.error("%s", said)


def guides(
    name: str,
    directory: Path | None,
    tools: Mapping[str, Tool],
    skills: Mapping[str, Skill],
    skill_problems: list[str],
) -> list[Skill]:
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


def resources(
    files: FileDirectory,
    name: str,
    plugin: type[Any],
    directory: Path | None,
) -> None:
    """Quarantine a broken file contribution without disabling the plugin."""
    declaration = plugin.package_files
    if declaration is None:
        return
    try:
        if not isinstance(declaration, PackageFiles) or not isinstance(
            declaration.root, Path
        ):
            raise ValueError("declare PackageFiles with a Path")
        if not declaration.root.is_absolute():
            owner = next(
                base for base in plugin.__mro__ if "package_files" in vars(base)
            )
            parent = Path(inspect.getfile(owner)).parent
            if not parent.is_absolute() or ".." in declaration.root.parts:
                raise ValueError("use a directory beside the plugin module")
            declaration = PackageFiles(parent / declaration.root, declaration.indexed)
        files._register(name, declaration, directory)
    except (OSError, ValueError, RuntimeError, TypeError) as exc:
        problem = f"{name}: check the package file root and indexed paths ({exc})"
        files._errors.append(problem)
        log.warning("%s", problem)
