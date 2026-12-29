"""Resolve help and bind calls against the host's lazily loaded plugins."""

from __future__ import annotations

import inspect as inspect
from collections.abc import Callable as Callable
from collections.abc import Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import partial
from importlib.metadata import entry_points
from pathlib import Path as Path
from types import ModuleType
from typing import Any, Literal

from pydantic import TypeAdapter as TypeAdapter  # Param's annotations resolve here.

from mcp_dispatch import (
    _batch,
    _binding,
    _help,
    _reflection,
    _registration,
)
from mcp_dispatch import _invocation as _invoke
from mcp_dispatch import _skill_files as skill_files
from mcp_dispatch import calltext as calltext
from mcp_dispatch import lenient as lenient
from mcp_dispatch import tables as tables
from mcp_dispatch._batch import Batch as Batch
from mcp_dispatch._batch import current_get as current_get
from mcp_dispatch._batch import failed as failed
from mcp_dispatch._batch import get_scope as get_scope
from mcp_dispatch._batch import label as label
from mcp_dispatch._batch import parse_batch as parse_batch
from mcp_dispatch._batch import repaired as repaired
from mcp_dispatch._batch import report as report
from mcp_dispatch._binding import Help as Help
from mcp_dispatch._guide import Skill, _SkillSearch
from mcp_dispatch._package_files import KIND, FileDirectory, PackageFiles
from mcp_dispatch._reflection import CALL as CALL
from mcp_dispatch._reflection import CALLS_KEY as CALLS_KEY
from mcp_dispatch._reflection import KIND_KEY as KIND_KEY
from mcp_dispatch._reflection import MAX_CALLS as MAX_CALLS
from mcp_dispatch._reflection import NO_REPAIR as NO_REPAIR
from mcp_dispatch._reflection import PATH_KEY as PATH_KEY
from mcp_dispatch._reflection import RESERVED as RESERVED
from mcp_dispatch._reflection import SEARCH_PATH as SEARCH_PATH
from mcp_dispatch._reflection import Action as Action
from mcp_dispatch._reflection import Param as Param
from mcp_dispatch._reflection import sorted_by_name as sorted_by_name
from mcp_dispatch._registration import log as log
from mcp_dispatch._tags import SEARCH, Tool
from mcp_dispatch._tags import SEARCH_DESCRIPTION as SEARCH_DESCRIPTION
from mcp_dispatch._tags import TAG_ATTR as TAG_ATTR
from mcp_dispatch._tags import Tag as Tag
from mcp_dispatch._tags import standard_tools as standard_tools
from mcp_dispatch.docs import Doc as Doc
from mcp_dispatch.docs import parse as parse
from mcp_dispatch.errors import BAD_INPUT as BAD_INPUT
from mcp_dispatch.errors import NOT_FOUND, UNAVAILABLE, DispatchError
from mcp_dispatch.errors import PluginError as PluginError
from mcp_dispatch.index import MemoryIndex
from mcp_dispatch.index import meaning_available as _meaning_available

_active: ContextVar[Registry | None] = ContextVar("active_registry", default=None)

#: the entry point group plugins are found under unless the host names its own
GROUP = "mcp_dispatch.plugins"
SKILL_PACKAGE = "skill"


class Plugin:
    """Parent of every plugin: a namespace for a package's actions and skills."""

    __module__ = "mcp_dispatch.tags"
    registry: Registry
    #: the modules whose tagged functions are this package's actions
    modules: Sequence[ModuleType] = ()
    get_codes: Sequence[str] = ()
    get_schemes: Sequence[str] = ()
    package_files: PackageFiles | None = None

    @staticmethod
    def _guide_steps(registry: Registry) -> str:
        return ""

    def __getattribute__(self, name: str) -> object:
        value = super().__getattribute__(name)
        if name == "registry" and (view := _active.get()) is not None:
            if view._source is value:
                return view
        return value

    @classmethod
    def skills_dir(cls) -> Path | None:
        """Return the directory of skill files beside the plugin, if present."""
        try:
            found = Path(inspect.getfile(cls)).parent / "skills"
        except (TypeError, OSError):
            return None  # a class that no file defines has no skills beside it
        return found if found.is_dir() else None


def skills_plugin(read: str) -> type[Plugin]:
    """The skill package of a host whose reading tool is called ``read``."""

    class Skills(Plugin):
        """How-to guides: which calls to make for a task, in which order, and why."""

        __module__ = "mcp_dispatch.skills"
        list, get, search = skill_files.actions(read)

    return Skills


skills_plugin.__module__ = "mcp_dispatch.skills"


@dataclass(frozen=True)
class Package:
    name: str
    plugin: Plugin
    doc: Doc
    actions: dict[str, Action]
    search: Action | None = None  # its part of the one search
    skills_dir: Path | None = None  # where its skill files are, if it has any


@dataclass(frozen=True)
class Bound:
    """A checked call, not yet made."""

    registry: Registry
    action: Action
    params: Mapping[str, Any]
    repairs: tuple[str, ...] = ()
    others: tuple[Bound, ...] = ()
    supplied: frozenset[str] = field(init=False)

    def __post_init__(self) -> None:
        beside = None
        if (
            self.action.package == self.registry.builtin_skills
            and self.params.get(KIND_KEY) is None
        ):
            beside = partial(skill_files._guide_answer, self.registry, beside=True)
        tool = self.registry.tools[self.action.tool]
        operation = _invoke.prepare(self.action, self.params, tool, beside)
        self._operation: _invoke.Operation
        object.__setattr__(self, "_operation", operation)
        object.__setattr__(self, "action", operation.action)
        object.__setattr__(self, "supplied", frozenset(self.params))
        object.__setattr__(self, "params", operation.view())
        object.__setattr__(self, "repairs", self.repairs + operation.repairs)

    @property
    def tool(self) -> Tool:
        """Return the host tool captured when the call was checked."""
        return self._operation.tool

    def invoke(self, call: Any) -> object:
        """Invoke the prepared target or search group with the host's context."""
        token = _active.set(self.registry)
        try:
            if not self.others:
                return self._operation.invoke(call)
            operations = tuple(one._operation for one in (self, *self.others))
            return _invoke.together(operations, call)
        finally:
            _active.reset(token)

    def run(self, call: Any) -> str:
        """Run this invocation for a caller that expects a text answer."""
        return _invoke.text(self.action, self.invoke(call))


class Registry:
    """The host's tools, installed plugin packages, and their skills."""

    files: FileDirectory

    def __init__(
        self,
        tools: Sequence[Tool] | None = None,
        *,
        search: str | None = None,
        skill_search: Literal["meaning", "words"] = "meaning",
        builtin_skills: bool = True,
        doc_limit: int | None = None,
    ) -> None:
        if skill_search not in ("meaning", "words"):
            raise ValueError(
                f'skill_search must be "meaning" or "words", got {skill_search!r}'
            )
        if doc_limit is not None and doc_limit < 1:
            raise ValueError(f"doc_limit is a number of characters, got {doc_limit!r}")
        self.doc_limit = doc_limit
        self._source: Registry | None = None
        self._guide_allowed: Callable[[str], bool] | None = None
        self.builtin_skills: str | None = SKILL_PACKAGE if builtin_skills else None
        mode: Literal["meaning", "words"] = skill_search
        if skill_search == "meaning" and not _meaning_available():
            log.warning(
                "skill_search='meaning' requested without fastembed; falling back to 'words'"
            )
            mode = "words"
        self.index = MemoryIndex(mode)
        self._skill_search = _SkillSearch(self.index)
        self.skill_problems: list[str] = []
        self.tools, self.read_tool = _registration.tools(tools, search)
        self._routes = _batch.GetRoutes()
        self._packages: dict[str, Package] = {}
        self._skills: dict[str, Skill] = {}
        self._entries = _registration.EntryPoints()
        self.files = FileDirectory(
            lambda owner: self._entries.load(self.register, self.unavailable, owner)
        )
        self.unavailable: dict[str, str] = {}
        if builtin_skills:
            self.register(SKILL_PACKAGE, skills_plugin(self.read_tool))

    @property
    def packages(self) -> dict[str, Package]:
        """Every installed package by name, loading any pending entry points."""
        self._load_all()
        return self._packages

    @property
    def skills(self) -> dict[str, Skill]:
        """Every skill by name, loading any pending entry points."""
        self._load_all()
        return self._skills

    def names(self) -> list[str]:
        """The names of the packages installed here, loaded or not."""
        return sorted({*self._packages, *self._entries.found, *self.unavailable})

    @property
    def host_tools(self) -> list[Tool]:
        """The tools an action can be tagged with: all but the search."""
        return [t for t in self.tools.values() if t.name != SEARCH]

    def example_calls(self, text: str) -> Iterator[tuple[str, dict[str, Any]]]:
        """Every ``<tool> {json}`` in a text, for this host's tools."""
        return skill_files.example_calls(text, tuple(self.tools))

    # ------------------------------------------------------------ registration

    def register(self, name: str, plugin_cls: type[Plugin]) -> Package:
        """Reflect a plugin class under ``name``, the first part of its paths."""
        _registration.plugin_name(name, self._packages, self._entries.pending)
        if not (isinstance(plugin_cls, type) and issubclass(plugin_cls, Plugin)):
            raise TypeError(f"package {name!r}: {plugin_cls!r} is not a Plugin class")
        tool = getattr(plugin_cls, "_file_tool", None)
        if tool is not None and (name != KIND or tool != self.read_tool):
            raise ValueError(
                f"register {KIND} on the host read tool {self.read_tool!r}"
            )
        plugin = plugin_cls()
        plugin.registry = self
        actions, search = _reflection.reflect_package(self, name, plugin)
        directory = plugin_cls.skills_dir()
        package = Package(
            name, plugin, parse(plugin_cls.__doc__), actions, search, directory
        )
        raw_codes, raw_schemes = plugin.get_codes, plugin.get_schemes
        if isinstance(raw_codes, str) or isinstance(raw_schemes, str):
            raise ValueError("Supply codes and schemes as sequences of names")
        codes, schemes = tuple(raw_codes), tuple(raw_schemes)
        if codes or schemes:
            if "get" not in actions or actions["get"].tool != self.read_tool:
                raise ValueError("Declare a get action to register get prefixes")
            self._routes.add(name, codes, schemes, commit=False)
        found = _registration.guides(
            name, directory, self.tools, self._skills, self.skill_problems
        )
        _registration.resources(self.files, name, plugin_cls, directory)
        if codes or schemes:
            self._routes.add(name, codes, schemes)
        self._packages[name] = package
        self._skills.update({skill.name: skill for skill in found})
        self._skill_search.keep(self._skills.values())
        return package

    def load_entry_points(self, group: str = GROUP) -> None:
        """Discover lazy plugin entry points under ``group`` without loading them."""
        self._entries.discover(entry_points(group=group), self._packages)

    def _load_all(self) -> None:
        self._entries.load(self.register, self.unavailable)

    # ------------------------------------------------------------------ lookup

    def shown(self) -> list[Package]:
        """The packages by name; the skill package only where a plugin ships a skill."""
        return [
            p
            for p in sorted_by_name(self.packages)
            if p.name != self.builtin_skills or self.skills
        ]

    def package(self, name: str) -> Package:
        """One package, loaded if this is its first use; no other is."""
        if name in self._entries.found and name not in self._packages:
            self._entries.load(self.register, self.unavailable, name)
        if (found := self._packages.get(name)) is not None:
            return found
        if name in self.unavailable:
            raise DispatchError(
                UNAVAILABLE, f"{name} cannot be loaded on this server", hint=NO_REPAIR
            )
        shown = ", ".join(p.name for p in self.shown())
        raise DispatchError(
            NOT_FOUND,
            f"no package {name!r} is installed here",
            hint=f"installed: {shown}" if shown else None,
        )

    def action(self, package: str, name: str) -> Action:
        """Look up one action, loading its package on first use."""
        if (found := self.package(package).actions.get(name)) is not None:
            return found
        raise DispatchError(
            NOT_FOUND,
            f"{package} has no action {name!r}",
            hint=f'the path "{package}/?" lists its actions',
        )

    def actions(self) -> list[Action]:
        """List all installed actions in registration order."""
        return [a for p in self.packages.values() for a in p.actions.values()]

    def searchers(self) -> list[Action]:
        """Each package's part of the search: wildcard first, then by package name."""
        found = [
            p.search
            for p in self.packages.values()
            if p.search is not None and (p.name != self.builtin_skills or self.skills)
        ]
        return sorted(found, key=lambda a: (bool(a.kinds), a.package))

    def _skill_steps(self, skill: Skill) -> str:
        package = self._packages.get(skill.package)
        if package and (steps := package.plugin._guide_steps(self)):
            return "\n\n" + steps
        return ""

    def used_by(self, path: str) -> list[str]:
        """The skills whose example calls name this path."""
        return [s.name for s in self.skills.values() if path in s.uses]

    def best_skills(self, q: str, limit: int = 2) -> list[Skill]:
        """Return the top ``limit`` guides matching ``q``."""
        if limit <= 0:
            return []
        found, _ = self._skill_search.matches(self.skills.values(), q)
        return found[:limit]

    # ---------------------------------------------------------------- the call

    resolve_alias: Callable[[str], str | None] | None = None
    availability: Callable[[], Mapping[str, str]] | None = None
    help_limit: int | None = None
    write_batch: Literal["atomic", "independent"] = "atomic"
    _get_allowed: Callable[[str], bool] | None = None

    def register_get(
        self, kind: str, *, codes: Sequence[str] = (), schemes: Sequence[str] = ()
    ) -> None:
        """Register numeric handle prefixes or schemes without a trailing colon."""
        if kind not in self.names():
            raise ValueError("Register the package before its get prefixes")
        self._routes.add(kind, codes, schemes)

    def _route_each(
        self,
        item: Mapping[str, Any],
        *,
        resolve: Callable[[str], str | None] | None = None,
    ) -> list[dict[str, Any] | DispatchError]:
        if self.read_tool not in self.tools:
            if _batch._bare_get(item):
                msg = f"this host has no tool {self.read_tool!r}"
                return [DispatchError(NOT_FOUND, msg)]
            return [dict(item)]
        if "path" not in item and "id" in item:
            self._load_all()
        routes = (self._source or self)._routes
        return routes.route_each(
            item,
            resolve or self.resolve_alias,
            read_tool=self.read_tool,
            allowed=self._get_allowed,
        )

    def route_get(
        self,
        item: Mapping[str, Any],
        *,
        resolve: Callable[[str], str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Return ordered scalar get calls. A host may supply alias ownership."""
        out: list[dict[str, Any]] = []
        for entry in self._route_each(item, resolve=resolve):
            if isinstance(entry, DispatchError):
                raise entry
            out.append(entry)
        return out

    def batch(self, arguments: Mapping[str, Any], tool: str = "") -> Batch | None:
        """Expand explicit batches and mixed get reads in request order."""
        return _batch.batch(self.route_get, arguments, tool, read_tool=self.read_tool)

    def resolve(self, tool: str, arguments: Mapping[str, Any]) -> Help | Bound:
        """What a call on ``tool`` asks for: help, or a checked call to run."""
        args = _batch.canonical(
            self.route_get, tool, arguments, read_tool=self.read_tool
        )
        target = _binding.route(self, tool, args)
        if target is None:
            return _binding.resolve_search(self, args)
        return target if isinstance(target, Help) else self.bind(target, args)

    def bind_search(self, action: Action, args: Mapping[str, Any]) -> Bound:
        """Bind a search call, passing ``t`` only if the searcher accepts it."""
        if KIND_KEY not in {p.name for p in action.params}:
            args = {k: v for k, v in args.items() if k != KIND_KEY}
        return self.bind(action, args)

    def bind(self, action: Action, args: Mapping[str, Any]) -> Bound:
        """Validate and bind ``args`` to ``action``."""
        return Bound(self, action, args)

    def help(self, path: str) -> str:
        """Render compact help for ``path`` (without its trailing ``?``)."""
        return _help.render(self, path, width=None)

    def terminal_help(self, path: str, width: int) -> str:
        """Render help wrapped for a terminal of ``width`` columns."""
        return _help.render(self, path, width=width)

    def _action_lines(self, page: _help.Page, action: Action) -> None:
        _help.action_lines(page, action, self.used_by)


def build_registry(
    tools: Sequence[Tool] | None = None,
    *,
    search: str | None = None,
    group: str = GROUP,
) -> Registry:
    """Create a Registry and discover entry-point plugins under ``group``."""
    registry = Registry(tools, search=search)
    registry.load_entry_points(group)
    return registry
