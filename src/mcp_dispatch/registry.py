"""The dispatcher: a path names a package and an action; the call is made by
reflection.

The tools are the host's: it hands the registry its list (tags.py), and an
action is tagged with the name of one of them.

A plugin that is found through its entry point is loaded when it is first
used: at the first call or help for one of its paths, or when everything
installed is asked for (``?``, a search, the skills). One that cannot be
loaded then, or is tagged for a tool the host does not have, does not stop
the host: its paths answer ``Unavailable``, the log has the reason, and the
check, run when the host is deployed, names it.

``resolve(tool, arguments)`` takes what arrived on one of the tools. The
reserved key ``path`` says where the call goes; every other key is a flat
argument of the action. A path that ends in ``?`` is answered with help
generated from the signatures and docstrings, on any tool, and calls nothing.
Otherwise the arguments are checked against the action's type hints and the
call is handed back, bound, for the caller to run inside its transaction.

Several calls can come in one: ``{"calls": [{...}, {...}]}`` holds n full
calls for the same tool. ``batch`` takes them apart and ``report`` puts their
answers together; each is resolved and run as if it had come alone, so no
action deals with lists of calls.

There is one search, the tool ``search``, which the dispatcher brings itself
and which takes no path: ``t`` names one kind and the call goes to the
package that finds that kind; without ``t`` every package is asked whose
search takes the arguments given. Several kinds are several calls. Short
argument names (``t``, ``q``) are the only names: there are no aliases.

JSON that arrives as text (a list of calls, a list argument) is read with
the usual slips repaired (lenient.py), and the answer says what was repaired.

Plugins are found through a Python entry point group that the host names:
the entry point's name is the package, the first part of the path, and its
value is the plugin class. The dispatcher reflects the tagged methods and the
skills itself; a plugin makes no register call.
"""

from __future__ import annotations

import inspect
import json
import logging
import math
import re
import threading
import typing
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import entry_points
from itertools import groupby
from pathlib import Path
from typing import Any, Literal

from pydantic import TypeAdapter, ValidationError

from mcp_dispatch import calltext, lenient, tables
from mcp_dispatch import skills as skill_files
from mcp_dispatch.docs import Doc, parse
from mcp_dispatch.errors import (
    BAD_INPUT,
    NOT_FOUND,
    UNAVAILABLE,
    DispatchError,
    PluginError,
)
from mcp_dispatch.index import MemoryIndex
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import (
    SEARCH,
    SEARCH_DESCRIPTION,
    TAG_ATTR,
    Plugin,
    Tag,
    Tool,
    standard_tools,
)

log = logging.getLogger("mcp_dispatch")

#: the entry point group plugins are found under unless the host names its own
GROUP = "mcp_dispatch.plugins"
PATH_KEY = "path"
CALLS_KEY = "calls"
#: the keys of a call that are the dispatcher's own, never an action's argument
RESERVED = (PATH_KEY, CALLS_KEY)
MAX_CALLS = 20  # in one batch
SEARCH_PATH = SEARCH  # what the search is called in help; no package may take it
KIND_KEY = "t"  # the kind a search is for
#: the name of a parameter that is handed the host's call itself
CALL = "call"
#: the hint of a refusal that no call of an assistant can repair
NO_REPAIR = (
    "no call repairs it, and you cannot: tell the person that the operator of"
    " this server has to look at its log"
)
SKILL_PACKAGE = "skill"

_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]*$")

_REQUIRED: Any = inspect.Parameter.empty


@dataclass(frozen=True)
class Param:
    name: str
    adapter: TypeAdapter[Any]
    #: as it is written in JSON, which is how help and a hint show it;
    #: _REQUIRED when the parameter has none
    default: Any
    text: str  # its line of the docstring's Args section

    @property
    def required(self) -> bool:
        return self.default is _REQUIRED

    def type_text(self) -> str:
        return _type_text(self.adapter.json_schema())


@dataclass(frozen=True)
class Action:
    """A tagged function with its tool, arguments and help."""

    package: str
    name: str
    tool: str  # the name of the tool it is called through
    kinds: tuple[str, ...]
    fn: Callable[..., Any]
    params: tuple[Param, ...]
    doc: Doc
    search: bool = False
    #: the names that stand before the `*` of the function: what the host
    #: hands to it for a call (see :func:`_handed`)
    hands: tuple[str, ...] = (CALL,)
    #: where the function is defined, a module or the plugin: it is looked up
    #: there by its name at each call (see :meth:`function`)
    owner: Any = None

    def function(self) -> Callable[..., Any]:
        """The function to call now: what its module, or its plugin, has under
        the action's name at this moment. So a test that replaces a function
        where it is defined (``monkeypatch.setattr(handlers, "put", ...)``)
        replaces the action, as it replaces every other use of that name."""
        if self.owner is None:
            return self.fn
        found: Callable[..., Any] = getattr(self.owner, self.name, self.fn)
        return found

    @property
    def path(self) -> str:
        """Return the path shown in help for this action."""
        return SEARCH_PATH if self.search else f"{self.package}/{self.name}"

    def signature(self) -> str:
        """List the arguments in declaration order with their JSON defaults."""
        parts = [
            p.name if p.required else f"{p.name}={json.dumps(p.default)}"
            for p in self.params
        ]
        return f"{self.path}({', '.join(parts)})"


@dataclass(frozen=True)
class Package:
    name: str
    plugin: Plugin
    doc: Doc
    actions: dict[str, Action]
    search: Action | None = None  # its part of the one search
    skills_dir: Path | None = None  # where its skill files are, if it has any


@dataclass(frozen=True)
class Help:
    """The answer to a path that ends in ``?``: nothing was called."""

    text: str


class _HelpPage:
    """Collect help in the compact form, or lay it out at a terminal width."""

    def __init__(self, width: int | None) -> None:
        self.width = width
        self.lines: list[str] = []

    def prose(self, *lines: str) -> None:
        if self.width is None:
            self.lines.extend(lines)
        else:
            for block in lines:
                for line in block.split("\n"):
                    self.lines.extend(tables.wrap_line(line, self.width))

    def verbatim(self, line: str) -> None:
        self.lines.append(line)

    def gap(self) -> None:
        if self.width is not None and self.lines and self.lines[-1]:
            self.lines.append("")

    def table(
        self,
        headings: tuple[str, ...],
        rows: Sequence[tuple[str, ...]],
        compact: Iterable[str],
    ) -> None:
        if self.width is None:
            self.lines.extend(compact)
        else:
            self.lines.extend(tables.render(headings, rows, self.width))


@dataclass(frozen=True)
class Bound:
    """A checked call, not yet made."""

    registry: Registry
    action: Action
    params: dict[str, Any]
    #: what was repaired to read an argument sent as JSON text
    repairs: tuple[str, ...] = ()
    #: a search of several packages: the others, asked after this one
    others: tuple[Bound, ...] = ()

    @property
    def tool(self) -> Tool:
        """Return the host tool that carries this call."""
        return self.registry.tools[self.action.tool]

    def run(self, call: Any) -> str:
        """Make the call. ``call`` is the host's: whatever its actions need
        about this one call (a connection, who is calling). The dispatcher
        passes it on as the action's first argument and never looks inside."""
        if not self.others:
            return self._answer(call)
        answers = []
        for one in (self, *self.others):
            if (
                one.action.package == self.registry.builtin_skills
                and one.params.get(KIND_KEY) is None
            ):
                # An unsolicited guide is optional. Score it only when the
                # checked search actually runs (check also resolves examples).
                said = skill_files._guide_answer(
                    one.registry, **one.params, beside=True
                )
                if not said:
                    continue
            else:
                said = one._answer(call)
            answers.append((one.action.package, said))
        if len(answers) == 1:
            return answers[0][1]
        return "\n\n".join(f"[{package}]\n{said}" for package, said in answers)

    def _answer(self, call: Any) -> str:
        answer = self.action.function()(*_handed(self.action, call), **self.params)
        if not isinstance(answer, str):
            raise TypeError(f"{self.action.path} returned {type(answer).__name__}")
        return answer


def _handed(action: Action, call: Any) -> list[Any]:
    """What the host hands to a function for one call, by the names that stand
    before its `*`: a parameter called ``call`` gets the call itself, any other
    gets what the call holds under that name. So a function asks for the whole
    call, or for the parts of it that it needs, and a test calls it with just
    those."""
    handed = []
    for name in action.hands:
        if name == CALL:
            handed.append(call)
            continue
        try:
            handed.append(getattr(call, name))
        except AttributeError:
            log.error(
                "%s asks for `%s`, which a call of this host does not hold: %r",
                action.path,
                name,
                type(call).__name__,
            )
            raise DispatchError(
                UNAVAILABLE,
                f"{action.path} was written for another server: it needs `{name}`,"
                " which a call here does not have",
                hint=NO_REPAIR,
            ) from None
    return handed


@dataclass(frozen=True)
class Batch:
    """Several calls that came in one."""

    calls: list[Mapping[str, Any]]
    repairs: tuple[str, ...] = ()


def _type_text(schema: Mapping[str, Any]) -> str:
    """A parameter's type in a few words, from its JSON schema."""
    if "enum" in schema:
        return "one of " + ", ".join(json.dumps(v) for v in schema["enum"])
    if "const" in schema:
        return json.dumps(schema["const"])
    if "anyOf" in schema:
        options = [_type_text(s) for s in schema["anyOf"] if s.get("type") != "null"]
        return " or ".join(dict.fromkeys(options))
    kind = schema.get("type", "any")
    if kind == "array":
        return f"list of {_type_text(schema.get('items', {}))}"
    bounds = [
        f"{word} {schema[key]}"
        for key, word in (
            ("minimum", "at least"),
            ("maximum", "at most"),
            ("exclusiveMinimum", "more than"),
            ("exclusiveMaximum", "less than"),
        )
        if key in schema
    ]
    return f"{kind}, {', '.join(bounds)}" if bounds else str(kind)


def _not_finite(value: Any) -> bool:
    """Whether a default holds inf or nan, which JSON cannot say."""
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, Mapping):
        return any(map(_not_finite, value.values()))
    return isinstance(value, (list, tuple, set, frozenset)) and any(
        map(_not_finite, value)
    )


def _json_default(where: str, p: inspect.Parameter, adapter: TypeAdapter[Any]) -> Any:
    """A parameter's default as it is written in JSON: an enum's value, a
    date's text. One that has no such form stops the start."""
    if p.default is _REQUIRED:
        return _REQUIRED
    try:
        if _not_finite(p.default):
            raise ValueError("inf and nan are not JSON")
        shown = adapter.dump_python(p.default, mode="json", warnings=False)
        json.dumps(shown, allow_nan=False)
    except Exception as exc:
        raise TypeError(
            f"{where}: the default of {p.name}, {p.default!r}, cannot be written"
            " as JSON"
        ) from exc
    return shown


def _tagged(
    package: str, plugin: Plugin
) -> list[tuple[str, Callable[..., Any], Tag, Any]]:
    """What a plugin publishes, by name: its tagged methods, and the tagged
    functions that the modules it names define, each with where it is defined
    (the plugin, or the module). One name is one function."""
    found: dict[str, tuple[Callable[..., Any], Tag, Any]] = {}
    for attr, member in inspect.getmembers(plugin, callable):
        tag = getattr(member, TAG_ATTR, None)
        if isinstance(tag, Tag):
            found[attr] = (member, tag, plugin)
    for module in plugin.modules:
        if not inspect.ismodule(module):
            raise TypeError(
                f"package {package!r}: `modules` lists modules, not {module!r}"
            )
        for attr, member in vars(module).items():
            tag = getattr(member, TAG_ATTR, None)
            if not isinstance(tag, Tag) or not inspect.isfunction(member):
                continue
            if member.__module__ != module.__name__:
                continue  # imported here, defined elsewhere
            if attr != member.__name__:
                raise TypeError(
                    f"{package}/{member.__name__} has a second name, {attr!r}, in"
                    f" {module.__name__}; an action has one name"
                )
            if attr in found:
                raise TypeError(
                    f"{package}/{attr} is defined twice: {module.__name__} has it,"
                    " and so has the plugin class or another of its modules"
                )
            found[attr] = (member, tag, module)
    return [(attr, *found[attr]) for attr in sorted(found)]


def _reflect(
    package: str, name: str, fn: Callable[..., Any], tag: Tag, owner: Any = None
) -> Action:
    """An action from a bound method or a plain function. What stands
    before the `*` of its signature is the host's, handed over by name
    (:func:`_handed`); what stands after it is an argument of the call."""
    where = f"{package}/{name}"
    if inspect.iscoroutinefunction(fn) or inspect.isasyncgenfunction(fn):
        raise TypeError(
            f"{where} is `async def`; an action is a plain `def` that returns text"
        )
    if inspect.isgeneratorfunction(fn):
        raise TypeError(
            f"{where} has a `yield`; an action is a plain `def` that returns text"
        )
    declared = list(inspect.signature(fn).parameters.values())
    hints = typing.get_type_hints(fn, include_extras=True)
    doc = parse(fn.__doc__)
    hands: list[str] = []
    params = []
    for p in declared:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            raise TypeError(f"{where}: {p.name} must be a named parameter")
        if p.kind is not p.KEYWORD_ONLY:
            # before the `*`: the host's. One that the docstring describes as
            # an argument was meant to stand after it
            if p.name != CALL and p.name in doc.args:
                raise TypeError(
                    f"{where}: {p.name} stands before the `*`, where the host"
                    " hands things over; an argument of the call stands after"
                    f" it: def {name}({', '.join([*hands, '*', p.name])}, ...)"
                )
            hands.append(p.name)
            continue
        if p.name in RESERVED:
            raise TypeError(f"{where}: no parameter may be called {p.name!r}")
        if p.name not in hints:
            raise TypeError(f"{where}: {p.name} needs a type hint")
        adapter = TypeAdapter(hints[p.name])
        try:
            adapter.json_schema()
        except Exception as exc:
            # found here, not when an assistant asks for help and gets none
            raise TypeError(
                f"{where}: the type of {p.name}, {hints[p.name]!r}, cannot be"
                " written as a JSON schema; an argument is one JSON key of the"
                " call: a str, int, float, bool, a list or dict of those, a Literal"
            ) from exc
        default = _json_default(where, p, adapter)
        params.append(Param(p.name, adapter, default, doc.args.get(p.name, "")))
    return Action(
        package,
        name,
        tag.tool,
        tag.kinds,
        fn,
        tuple(params),
        doc,
        search=tag.search,
        hands=tuple(hands),
        owner=owner,
    )


class Registry:
    """The host's tools, the packages installed here, their actions and their
    skills.

    ``tools`` is the host's list, in the order a client sees them; left out,
    the standard set (``standard_tools()``). The ``search`` tool is added to
    it: ``search`` replaces what a client is told about it. The skill package
    is registered at once, its two actions under the first tool that only
    reads. ``builtin_skills=False`` leaves it out, so that a host can register
    a package of its own called ``skill``; ``skills`` then holds only what
    plugins ship. ``doc_limit`` is how many characters the check lets an
    action's docstring have; left out, ``check.MAX_DOC``.

    A plugin's skills are read from the headers of its skill files when it
    is registered. A skill that cannot be read is left out, with a line in
    the log, and what is wrong with it is kept in ``skill_problems``, which
    the check prints.
    Set ``skill_search="words"`` to match guides by shared words without loading the model.
    """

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
        #: characters one action's docstring may have in the check; None: the
        #: library's own limit (``check.MAX_DOC``)
        self.doc_limit = doc_limit
        #: the name of the library's guide package, or None on a host that owns
        #: the name ``skill`` itself
        self.builtin_skills: str | None = SKILL_PACKAGE if builtin_skills else None
        #: the store in memory behind the one search (index.py): the how-to
        #: guides are its first kind
        self.index = MemoryIndex(skill_search)
        self._skill_search = skill_files._SkillSearch(self.index)
        self.skill_problems: list[str] = []
        self.tools: dict[str, Tool] = {}
        for tool in standard_tools() if tools is None else tools:
            if not _NAME_RE.match(tool.name):
                raise ValueError(f"a tool name is lower case, a-z 0-9 _ -: {tool!r}")
            if tool.name == SEARCH:
                raise ValueError(
                    f"{SEARCH!r} is the dispatcher's own tool; a host does not"
                    " list it (its description: Registry(..., search=...))"
                )
            if tool.name in self.tools:
                raise ValueError(f"the tool {tool.name!r} is listed twice")
            self.tools[tool.name] = tool
        reading = [t.name for t in self.tools.values() if not t.writes]
        if not reading:
            raise ValueError(
                "a host needs one tool that only reads (Tool(..., writes=False)):"
                " the skills are read through it"
            )
        #: the first tool that only reads
        self.read_tool = reading[0]
        self.tools[SEARCH] = Tool(SEARCH, search or SEARCH_DESCRIPTION, writes=False)
        self._packages: dict[str, Package] = {}
        self._skills: dict[str, Skill] = {}
        #: plugins found through their entry points and not loaded yet
        self._pending: dict[str, Any] = {}
        #: the entry point each such package came from, as it is written
        self._found: dict[str, str] = {}
        #: the packages that could not be loaded, each with what is wrong
        self.unavailable: dict[str, str] = {}
        # calls come in on several threads: a package is loaded once
        self._loading = threading.RLock()
        if builtin_skills:
            self.register(SKILL_PACKAGE, skill_files.skills_plugin(self.read_tool))

    @property
    def packages(self) -> dict[str, Package]:
        """Every package, by name. Asking for them loads those that were not
        used yet: a call for one path loads one package (:meth:`package`)."""
        self._load_all()
        return self._packages

    @property
    def skills(self) -> dict[str, Skill]:
        """Every skill, by name, of every package: asking loads them all."""
        self._load_all()
        return self._skills

    def names(self) -> list[str]:
        """The names of the packages installed here, loaded or not."""
        return sorted({*self._packages, *self._pending, *self.unavailable})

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
        if not _NAME_RE.match(name):
            raise ValueError(f"a package name is lower case, a-z 0-9 _ -: {name!r}")
        if name in self._packages or name in self._pending:
            raise ValueError(f"package {name!r} is registered already")
        if name == SEARCH_PATH:
            raise ValueError(f"{SEARCH_PATH!r} is the search, not a package")
        if not (isinstance(plugin_cls, type) and issubclass(plugin_cls, Plugin)):
            raise TypeError(f"package {name!r}: {plugin_cls!r} is not a Plugin class")
        plugin = plugin_cls()
        plugin.registry = self
        actions: dict[str, Action] = {}
        search: Action | None = None
        for attr, member, tag, owner in _tagged(name, plugin):
            if not tag.search and (tag.tool not in self.tools or tag.tool == SEARCH):
                raise ValueError(
                    f"{name}/{attr} is tagged for the tool {tag.tool!r}, which this"
                    " host does not have; its tools are "
                    + ", ".join(t.name for t in self.host_tools)
                )
            if not tag.search:
                actions[attr] = _reflect(name, attr, member, tag, owner)
            elif search is None:
                search = _reflect(name, attr, member, tag, owner)
            else:
                raise TypeError(f"package {name!r} has two searches; it gets one")
        directory = plugin_cls.skills_dir()
        package = Package(
            name, plugin, parse(plugin_cls.__doc__), actions, search, directory
        )
        found: list[Skill] = []
        if directory is not None:
            found, problems = skill_files.scan(name, directory, tuple(self.tools))
            self.skill_problems += problems
            for problem in problems:
                log.warning("a skill is left out: %s", problem)
        for skill in found:
            if skill.name in self._skills:
                raise ValueError(
                    f"package {name!r}: a skill called {skill.name!r} exists already"
                    f" (from {self._skills[skill.name].package!r})"
                )
        self._packages[name] = package
        self._skills.update({skill.name: skill for skill in found})
        self._skill_search.keep(self._skills.values())
        return package

    def load_entry_points(self, group: str = GROUP) -> None:
        """Take note of every plugin installed under ``group``. None is loaded
        here: an entry point's name is the package, and its class is loaded
        when the package is first used. What can be known without loading
        stops the start: a name that is no package's name, and one name for
        two plugins."""
        for ep in sorted(entry_points(group=group), key=lambda e: e.name):
            name = ep.name
            if self._found.get(name) == ep.value:
                continue  # found before: looking twice adds nothing
            wrong = None
            if not _NAME_RE.match(name):
                wrong = f"a package name is lower case, a-z 0-9 _ -: {name!r}"
            elif name == SEARCH_PATH:
                wrong = f"{SEARCH_PATH!r} is the search, not a package"
            elif name in self._packages or name in self._found:
                wrong = f"package {name!r} is registered already"
            if wrong:
                raise PluginError(
                    f"the plugin {name!r} ({ep.value}) cannot be loaded: {wrong}"
                )
            self._pending[name] = ep
            self._found[name] = ep.value

    def _load(self, name: str) -> None:
        """Load one package that was found and not used yet. One that cannot
        be loaded is kept in ``unavailable`` with what is wrong, and logged."""
        with self._loading:
            ep = self._pending.pop(name, None)
            if ep is None:
                return  # loaded meanwhile, by another call
            try:
                self.register(name, ep.load())
            except Exception as exc:
                said = f"the plugin {name!r} ({ep.value}) cannot be loaded: {exc}"
                self.unavailable[name] = said
                log.error("%s", said)

    def _load_all(self) -> None:
        # always through the lock: a package another call is loading right now
        # is no longer pending and not yet there
        with self._loading:
            for name in sorted(self._pending):
                self._load(name)

    # ------------------------------------------------------------------ lookup

    def shown(self) -> list[Package]:
        """The packages by name; the skill package only where a plugin ships
        a skill."""
        return [
            p
            for p in sorted_by_name(self.packages)
            if p.name != self.builtin_skills or self.skills
        ]

    def package(self, name: str) -> Package:
        """One package, loaded if this is its first use; no other is."""
        if name in self._found and name not in self._packages:
            self._load(name)  # waits where another call is loading it
        found = self._packages.get(name)
        if found is None and name in self.unavailable:
            raise DispatchError(
                UNAVAILABLE,
                f"{name} cannot be loaded on this server",
                hint=NO_REPAIR,
            )
        if found is None:
            shown = ", ".join(p.name for p in self.shown())
            raise DispatchError(
                NOT_FOUND,
                f"no package {name!r} is installed here",
                hint=f"installed: {shown}" if shown else None,
            )
        return found

    def action(self, package: str, name: str) -> Action:
        """Look up one action, loading its package on first use."""
        found = self.package(package).actions.get(name)
        if found is None:
            raise DispatchError(
                NOT_FOUND,
                f"{package} has no action {name!r}",
                hint=f'the path "{package}/?" lists its actions',
            )
        return found

    def actions(self) -> list[Action]:
        """List all installed actions in registration order."""
        return [a for p in self.packages.values() for a in p.actions.values()]

    def searchers(self) -> list[Action]:
        """Each package's part of the search: those that take any kind first,
        then by package name. The skill package takes part only when there is a
        skill to find."""
        found = [
            p.search
            for p in self.packages.values()
            if p.search is not None
            # the skills are asked only where a plugin ships some
            and (p.name != self.builtin_skills or self.skills)
        ]
        return sorted(found, key=lambda a: (bool(a.kinds), a.package))

    def used_by(self, path: str) -> list[str]:
        """The skills whose example calls name this path."""
        return [s.name for s in self.skills.values() if path in s.uses]

    def best_skills(self, q: str, limit: int = 2) -> list[Skill]:
        """The skills that fit a task said in plain words, best first: for a
        host that wants to hand an assistant the one or two it will need."""
        if limit <= 0:
            return []
        found, _ = self._skill_search.matches(self.skills.values(), q)
        return found[:limit]

    # ---------------------------------------------------------------- the call

    def batch(self, arguments: Mapping[str, Any], tool: str = "") -> Batch | None:
        """The calls of ``{"calls": [...]}``, each to be resolved as if it had
        come alone; ``None`` when the arguments are one call. The list, or a
        call in it, may come as JSON text. ``tool`` is the tool they came on:
        a refusal shows the form of that tool's calls (a search has no path)."""
        if CALLS_KEY not in arguments:
            return None
        if tool == SEARCH:
            own, first = '"q"', '"q": "<words>"'
        else:
            own, first = f'"{PATH_KEY}"', f'"{PATH_KEY}": "<package>/<action>"'
        form = f'{{"{CALLS_KEY}": [{{{first}, ...}}, ...]}}'
        if len(arguments) > 1:
            raise DispatchError(
                BAD_INPUT,
                f'"{CALLS_KEY}" stands alone: each call inside it has its own'
                f" {own} and arguments",
                hint=form,
            )
        calls = arguments[CALLS_KEY]
        repairs: list[str] = []

        def read(text: str, what: str) -> Any:
            try:
                value, repaired = lenient.loads(text)
            except ValueError as exc:
                raise DispatchError(
                    BAD_INPUT, f"{what} is not JSON: {exc}", hint=form
                ) from exc
            if repaired:
                repairs.append(f"{what} ({', '.join(repaired)})")
            return value

        if isinstance(calls, str):
            calls = read(calls, f'"{CALLS_KEY}"')
        if isinstance(calls, list):
            calls = [
                read(one, f"call {n}") if isinstance(one, str) else one
                for n, one in enumerate(calls, 1)
            ]
        if (
            not isinstance(calls, list)
            or not calls
            or not all(isinstance(one, Mapping) for one in calls)
        ):
            raise DispatchError(
                BAD_INPUT, f'"{CALLS_KEY}" is a list of one or more calls', hint=form
            )
        if len(calls) > MAX_CALLS:
            raise DispatchError(
                BAD_INPUT,
                f"{len(calls)} calls in one; the limit is {MAX_CALLS}",
                hint="nothing was done; send them in smaller lists",
            )
        return Batch(calls, tuple(repairs))

    def resolve(self, tool: str, arguments: Mapping[str, Any]) -> Help | Bound:
        """What a call on ``tool`` asks for: help, or a checked call to run."""
        args = dict(arguments)
        if CALLS_KEY in args:
            raise DispatchError(
                BAD_INPUT,
                f'a call inside "{CALLS_KEY}" is one call: it cannot hold'
                f' "{CALLS_KEY}" itself',
            )
        if tool not in self.tools:
            raise ValueError(f"this host has no tool {tool!r}")
        path = args.pop(PATH_KEY, None)
        if tool == SEARCH:
            return self._on_search(path, args)
        if not isinstance(path, str) or not path.strip():
            raise DispatchError(
                BAD_INPUT,
                'a call needs a "path": "<package>/<action>"',
                hint='the path "?" lists what is installed',
            )
        path = path.strip()
        if path.endswith("?"):
            return Help(self.help(path[:-1]))
        if path == SEARCH_PATH:
            raise DispatchError(
                BAD_INPUT,
                f"the search is a tool of its own, `{SEARCH}`, not a path of `{tool}`",
                hint="nothing was done; send " + calltext.render(SEARCH, args),
            )
        parts = path.split("/")
        if len(parts) != 2 or not all(parts):
            raise DispatchError(
                BAD_INPUT,
                f'a path is "<package>/<action>", not {path!r}',
                hint='the path "?" lists what is installed',
            )
        action = self.action(parts[0], parts[1])
        self._through(tool, action.path, action.tool)
        return self.bind(action, args)

    def _on_search(self, path: Any, args: dict[str, Any]) -> Help | Bound:
        """A call on the search tool. It takes no path: the one use of a path
        there is help. An action's path is told which tool it goes through."""
        if path is None:
            return self._resolve_search(args)
        text = path.strip() if isinstance(path, str) else ""
        if text.endswith("?"):
            return Help(self.help(text[:-1]))
        package, _, name = text.partition("/")
        found = self.packages.get(package)
        action = found.actions.get(name) if found is not None else None
        if action is not None:
            self._through(SEARCH, action.path, action.tool)
        send = args or {"q": "<words>"}
        raise DispatchError(
            BAD_INPUT,
            f"the `{SEARCH}` tool takes no path",
            hint="nothing was done; send " + calltext.render(SEARCH, send),
        )

    def _through(self, tool: str, path: str, right: str) -> None:
        if tool != right:
            raise DispatchError(
                BAD_INPUT,
                f"{path} goes through the `{right}` tool, not `{tool}`",
                hint=f"nothing was done; send the same call with `{right}`",
            )

    def _resolve_search(self, args: dict[str, Any]) -> Bound:
        """The one search: to the package that finds the kind ``t``, or,
        without ``t``, to every package whose search takes these arguments."""
        searchers = self.searchers()
        kind = args.get(KIND_KEY)
        if kind is None:
            if not searchers:
                raise DispatchError(NOT_FOUND, "nothing installed here can be searched")
            bound, refusal = [], None
            for action in searchers:
                try:
                    bound.append(self.bind_search(action, args))
                except DispatchError as exc:
                    refusal = refusal or exc
            bound = self._unasked_skills(bound, args.get("q"))
            if not bound and refusal is not None:
                raise refusal
        else:
            if not isinstance(kind, str) or not kind.strip():
                raise DispatchError(
                    BAD_INPUT,
                    f'`{KIND_KEY}` is one kind, e.g. "note"',
                    hint="for several kinds send several calls: "
                    + self._several_kinds(searchers),
                )
            key = kind.strip().lower()
            rest = {k: v for k, v in args.items() if k != KIND_KEY}
            if key in ("*", "all", "any"):
                # every kind is the search without `t`: said with the
                # caller's own arguments, so that the retry asks the same
                raise DispatchError(
                    BAD_INPUT,
                    f"`{KIND_KEY}` names one kind; without it every kind is searched",
                    hint="nothing was done; send " + calltext.render(SEARCH, rest),
                )
            if "," in key:
                several = [
                    {**rest, KIND_KEY: one.strip()}
                    for one in kind.split(",")
                    if one.strip()
                ]
                raise DispatchError(
                    BAD_INPUT,
                    f"`{KIND_KEY}` names one kind, not several",
                    hint="nothing was done; send one call for each kind: "
                    + calltext.render(SEARCH, {CALLS_KEY: several}),
                )
            # a kind that a package names is that package's, also the skills'
            # where no plugin ships one: the answer is then that there are none
            named = [
                p.search
                for p in sorted_by_name(self.packages)
                if p.search is not None and key in p.search.kinds
            ]
            if len(named) > 1 and not self.skills:
                # a plugin finds this kind itself: the built-in package has
                # nothing to add where no skill file is installed
                named = [a for a in named if a.package != self.builtin_skills]
            chosen = named or [a for a in searchers if not a.kinds]
            if not chosen:
                kinds = [k for a in searchers for k in a.kinds]
                raise DispatchError(
                    NOT_FOUND,
                    f"nothing installed here finds the kind {kind!r}",
                    hint="kinds: " + ", ".join(kinds) if kinds else None,
                )
            bound = [self.bind_search(action, args) for action in chosen]
        return Bound(
            self,
            bound[0].action,
            bound[0].params,
            tuple(r for one in bound for r in one.repairs),
            tuple(bound[1:]),
        )

    def _unasked_skills(self, bound: list[Bound], q: Any) -> list[Bound]:
        """Word-only hosts can choose the answering packages during binding.
        Matching by meaning waits until the bound search actually runs."""
        skills = [b for b in bound if b.action.package == self.builtin_skills]
        if not skills or not self._skill_search.words_only:
            return bound
        if len(bound) == 1:
            skills[0].params[KIND_KEY] = skill_files.KIND
        elif not self._skill_search.matches(
            self.skills.values(), q if isinstance(q, str) else "", beside=True
        )[0]:
            return [b for b in bound if b.action.package != self.builtin_skills]
        return bound

    def bind_search(self, action: Action, args: Mapping[str, Any]) -> Bound:
        """``t`` chose the package; it is passed on only to a search that
        filters by it."""
        if KIND_KEY not in {p.name for p in action.params}:
            args = {k: v for k, v in args.items() if k != KIND_KEY}
        return self.bind(action, args)

    def bind(self, action: Action, args: Mapping[str, Any]) -> Bound:
        """The call with its arguments as the action's type hints want them,
        or ``BadInput`` naming every argument that is unknown, missing or of
        the wrong type."""
        known = {p.name: p for p in action.params}
        problems = [f"unknown argument `{name}`" for name in args if name not in known]
        out: dict[str, Any] = {}
        repairs = []
        for p in action.params:
            if p.name not in args:
                if p.required:
                    problems.append(f"`{p.name}` is missing")
                continue
            try:
                out[p.name], repaired = _validate(p, args[p.name])
                if repaired:
                    repairs.append(f"`{p.name}` ({', '.join(repaired)})")
            except ValidationError as exc:
                first = exc.errors(include_url=False)[0]
                problems.append(f"`{p.name}`: {first['msg']} ({p.type_text()})")
        if problems:
            raise DispatchError(
                BAD_INPUT,
                f"{action.path}: " + "; ".join(problems),
                hint=f'{action.signature()}; the path "{action.path}?" explains them',
            )
        return Bound(self, action, out, tuple(repairs))

    # -------------------------------------------------------------------- help

    def help(self, path: str) -> str:
        """Help for a path without its question mark: everything installed,
        one package, one action, or one parameter of an action."""
        return self._help(path, width=None)

    def terminal_help(self, path: str, width: int) -> str:
        """Lay out the same help for a person reading it at a terminal."""
        return self._help(path, width=width)

    def _help(self, path: str, width: int | None) -> str:
        page = _HelpPage(width)
        parts = [part for part in path.strip().split("/") if part]
        if not parts:
            self._help_root(page)
        elif parts[0] == SEARCH_PATH and len(parts) <= 2:
            self._help_search(page, parts[1] if len(parts) == 2 else None)
        elif len(parts) == 1:
            self._help_package(page, self.package(parts[0]))
        else:
            action = self.action(parts[0], parts[1])
            if len(parts) == 2:
                page.prose(f"{action.path} (tool: {action.tool}): {action.doc.summary}")
                self._action_lines(page, action)
            elif len(parts) == 3:
                for p in action.params:
                    if p.name == parts[2]:
                        _help_param(page, f"{action.path}/{p.name}", p)
                        break
                else:
                    raise DispatchError(
                        NOT_FOUND,
                        f"{action.path} has no argument {parts[2]!r}",
                        hint=action.signature(),
                    )
            else:
                raise DispatchError(
                    BAD_INPUT,
                    f"help goes as deep as <package>/<action>/<argument>?, not {path!r}",
                )
        return "\n".join(page.lines)

    def _help_root(self, page: _HelpPage) -> None:
        shown = self.shown()
        page.prose(
            "Packages installed here:" if shown else "No package is installed here."
        )
        if shown:
            rows = [(p.name, p.doc.summary) for p in shown]
            page.table(
                ("package", "what it is"),
                rows,
                (f"- {name}: {summary}" for name, summary in rows),
            )
        if self.searchers():
            page.gap()
            page.prose(
                f'Search: the `{SEARCH}` tool searches all of them, {SEARCH} {{"q":'
                f' "<words>"}}; the path "{SEARCH_PATH}?" shows its arguments.'
            )
        page.prose(
            "",
            'A call is one tool and one JSON object: "path" is "<package>/<action>",'
            " every other key is an argument of that action.",
            "Tools: "
            + ", ".join(f"`{t.name}` ({_does(t)})" for t in self.host_tools)
            + f". Each action goes through one of them. `{SEARCH}` takes no path.",
            f'Several calls at once: {{"{CALLS_KEY}": [{{...}}, {{...}}]}} holds up to'
            f" {MAX_CALLS} calls for one tool. Each runs on its own and all are"
            " answered together.",
            'next: "<package>/?" lists a package\'s actions; "<package>/<action>?"'
            " shows its arguments. A path ending in ? runs nothing.",
        )

    def _help_package(self, page: _HelpPage, package: Package) -> None:
        page.prose(f"{package.name}: {package.doc.summary}")
        rows = [
            (a.path, a.tool, a.doc.summary)
            for tool in self.host_tools
            for a in sorted_by_name(package.actions)
            if a.tool == tool.name
        ]

        def compact() -> Iterator[str]:
            for tool, actions in groupby(rows, key=lambda row: row[1]):
                yield f"through `{tool}`:"
                yield from (f"- {path}: {summary}" for path, _, summary in actions)

        if rows:
            page.gap()
            page.table(("action", "tool", "what it does"), rows, compact())
            page.gap()
        if package.search is not None and package.search in self.searchers():
            kinds = ", ".join(package.search.kinds) or "any kind"
            page.prose(f"found through the `{SEARCH}` tool: {kinds}")
        own = [s.name for s in self.skills.values() if s.package == package.name]
        if own:
            page.prose("skills: " + ", ".join(own))
        page.prose(f'next: "{package.name}/<action>?" shows an action\'s arguments')

    def _help_search(self, page: _HelpPage, param: str | None) -> None:
        searchers = self.searchers()
        if not searchers:
            raise DispatchError(NOT_FOUND, "nothing installed here can be searched")
        kinds = [
            (a.kinds or ("any other",), a.package)
            for a in sorted(searchers, key=lambda a: (not a.kinds, a.package))
        ]
        kinds_line = "Kinds: " + "; ".join(
            f"{', '.join(names)} ({package})" for names, package in kinds
        )
        if param is not None:
            if param == KIND_KEY:
                page.prose(kinds_line)
            for a in searchers:
                for p in a.params:
                    if p.name == param:
                        page.gap()
                        _help_param(page, f"{SEARCH_PATH}/{p.name} for {a.package}", p)
            if not page.lines:
                raise DispatchError(
                    NOT_FOUND,
                    f"{SEARCH_PATH} has no argument {param!r}",
                    hint="; ".join(a.signature() for a in searchers),
                )
            return
        page.prose(
            f"{SEARCH_PATH} (a tool of its own, it takes no path): one search over"
            f" everything installed. `{KIND_KEY}` names one kind and the package that"
            f" finds it answers; without `{KIND_KEY}` every package answers whose"
            " search takes the arguments given.",
        )
        page.gap()
        page.table(
            ("kind", "package"),
            [(name, package) for names, package in kinds for name in names],
            [kinds_line],
        )
        page.gap()
        page.verbatim(
            "For several kinds send several calls: " + self._several_kinds(searchers)
        )
        for action in searchers:
            page.gap()
            page.prose(f"[{action.package}] {action.doc.summary}")
            self._action_lines(page, action)

    def _several_kinds(self, searchers: list[Action]) -> str:
        """Two kinds in one call, as it is sent: with kinds that are found
        here where a package names some, with blanks where none does."""
        kinds = [kind for a in searchers for kind in a.kinds][:2]
        kinds += ["<kind>", "<another kind>"][len(kinds) :]
        calls = [{"q": "<words>", KIND_KEY: kind} for kind in kinds]
        return calltext.render(SEARCH, {CALLS_KEY: calls})

    def _action_lines(self, page: _HelpPage, action: Action) -> None:
        if action.doc.body:
            page.gap()
            page.prose(action.doc.body)
        if action.kinds and not action.search:
            page.prose("Works on: " + ", ".join(action.kinds))
        page.gap()
        if action.params:
            rows = [_param_row(p) for p in action.params]

            def compact() -> Iterator[str]:
                yield "Arguments:"
                yield from (f"- {row[0]} {_param_text(row)}" for row in rows)

            page.table(("argument", "type", "default", "what it is"), rows, compact())
        else:
            page.prose("Arguments: none")
        used = self.used_by(action.path) if not action.search else []
        if action.doc.returns or action.doc.example or used:
            page.gap()
        if action.doc.returns:
            page.prose(f"Returns: {action.doc.returns}")
        if action.doc.example:
            page.verbatim(f"Example: {action.doc.example}")
        if used:
            page.prose("Skills that use it: " + ", ".join(used))


def label(arguments: Mapping[str, Any], tool: str = "") -> str:
    """What a call of a batch is called in the report: its path, and on the
    search tool, which takes none, the search."""
    path = arguments.get(PATH_KEY)
    if isinstance(path, str) and path.strip():
        return path.strip()
    return SEARCH_PATH if tool == SEARCH else "(no path)"


def _does(tool: Tool) -> str:
    """What a tool's actions do, in a word or three, from how it is marked."""
    if not tool.writes:
        return "reads"
    return "cannot be undone" if tool.destructive else "writes"


def report(answers: list[tuple[str, str]]) -> str:
    """The answers of a batch as one text: (label, answer) in the order sent."""
    lost = [n for n, (_, text) in enumerate(answers, 1) if failed(text)]
    many = "1 call" if len(answers) == 1 else f"{len(answers)} calls, each on its own"
    head = f"{many}: {len(answers) - len(lost)} ok"
    if lost:
        head += f", {len(lost)} failed ({', '.join(map(str, lost))})."
        if len(answers) > 1:
            head += " A failed call did not stop or undo the others."
    else:
        head += "."
    parts = [head]
    parts += [f"[{n}] {name}\n{text}" for n, (name, text) in enumerate(answers, 1)]
    return "\n\n".join(parts)


def failed(answer: str) -> bool:
    """Whether an answer is a refusal; what was repaired may stand before it."""
    if answer.startswith(_REPAIRED):
        answer = answer.partition("\n")[2]
    return answer.startswith("[error:")


_REPAIRED = "note: JSON sent as text was repaired: "


def repaired(repairs: tuple[str, ...], answer: str) -> str:
    """An answer led by what was repaired to read the call, if anything was."""
    if not repairs:
        return answer
    return (
        f"{_REPAIRED}{'; '.join(repairs)}."
        " Check that the call below did what you meant.\n" + answer
    )


def sorted_by_name(things: Mapping[str, Any]) -> list[Any]:
    return [things[name] for name in sorted(things)]


def _param_row(p: Param) -> tuple[str, str, str, str]:
    return (
        p.name,
        p.type_text(),
        "required" if p.required else json.dumps(p.default),
        p.text,
    )


def _param_text(row: tuple[str, str, str, str]) -> str:
    _, kind, default, description = row
    need = default if default == "required" else f"default {default}"
    return f"({kind}; {need}): {description}".rstrip()


def _help_param(page: _HelpPage, heading: str, param: Param) -> None:
    row = _param_row(param)
    if page.width is None:
        page.prose(f"{heading} {_param_text(row)}")
    else:
        _, kind, default, description = row
        page.prose(heading, f"Type: {kind}", f"Default: {default}")
        if description:
            page.prose(f"Description: {description}")


def _validate(p: Param, value: Any) -> tuple[Any, tuple[str, ...]]:
    """The value as the hint wants it, and what was repaired to read it."""
    try:
        return p.adapter.validate_python(value), ()
    except ValidationError:
        # A list or an object sent as its JSON text, perhaps not quite JSON.
        if not (isinstance(value, str) and value.lstrip()[:1] in ("[", "{")):
            raise
        try:
            parsed, repairs = lenient.loads(value)
        except ValueError:
            pass
        else:
            return p.adapter.validate_python(parsed), repairs
        raise


def build_registry(
    tools: Sequence[Tool] | None = None,
    *,
    search: str | None = None,
    group: str = GROUP,
) -> Registry:
    """The registry of a running host: its tools and every plugin installed
    under its entry point group."""
    registry = Registry(tools, search=search)
    registry.load_entry_points(group)
    return registry
