"""Reflect plugin actions and their JSON parameters from signatures and tags."""

from __future__ import annotations

import inspect
import json
import math
import typing
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any, Protocol

from pydantic import BaseModel, TypeAdapter

from mcp_dispatch import _request
from mcp_dispatch._tags import SEARCH, TAG_ATTR, Tag, Tool
from mcp_dispatch.docs import Doc, parse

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

# Reflected types retain their original module paths for serialization.
_REQUIRED: Any = inspect.Parameter.empty


@dataclass(frozen=True)
class Param:
    __module__ = "mcp_dispatch.registry"

    name: str
    adapter: TypeAdapter[Any]
    #: as it is written in JSON, which is how help and a hint show it;
    #: _REQUIRED when the parameter has none
    default: Any
    text: str  # the description from Args or the model field
    typed: bool = False

    @property
    def required(self) -> bool:
        return self.default is _REQUIRED

    def type_text(self) -> str:
        return _type_text(self.adapter.json_schema(), self.typed)


@dataclass(frozen=True)
class Action:
    """A tagged function with its tool, arguments and help."""

    __module__ = "mcp_dispatch.registry"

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
    #: there by its name at binding (see :meth:`function`)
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
class TypedAction(Action):
    """The model selected by the original handler, also used in scoped copies."""

    model: type[BaseModel] = field(kw_only=True)


class PackageView(Protocol):
    """The package details needed to route calls and render help."""

    @property
    def name(self) -> str: ...

    @property
    def doc(self) -> Doc: ...

    @property
    def actions(self) -> Mapping[str, Action]: ...

    @property
    def search(self) -> Action | None: ...


class _Plugin(Protocol):
    modules: Sequence[ModuleType]


def _type_text(schema: Mapping[str, Any], typed: bool) -> str:
    """A parameter's type in a few words, from its JSON schema."""
    if "enum" in schema:
        return "one of " + ", ".join(json.dumps(v) for v in schema["enum"])
    if "const" in schema:
        return json.dumps(schema["const"])
    if "anyOf" in schema:
        options = [
            _type_text(s, typed)
            for s in schema["anyOf"]
            if typed or s.get("type") != "null"
        ]
        return " or ".join(dict.fromkeys(options))
    kind = schema.get("type", "any")
    if kind == "array":
        kind = f"list of {_type_text(schema.get('items', {}), typed)}"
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
    if typed:
        bounds.extend(
            f"{key} {schema[key]}"
            for key in (
                "minLength",
                "maxLength",
                "pattern",
                "minItems",
                "maxItems",
                "multipleOf",
            )
            if key in schema
        )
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


def sorted_by_name(things: Mapping[str, Any]) -> list[Any]:
    return [things[name] for name in sorted(things)]


def _tagged(
    package: str, plugin: _Plugin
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


def _parameter(
    where: str, p: inspect.Parameter, hints: dict[str, Any], doc: Doc
) -> Param:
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
    return Param(p.name, adapter, default, doc.args.get(p.name, ""))


def _parameters(
    where: str, declared: list[inspect.Parameter], hints: dict[str, Any], doc: Doc
) -> tuple[tuple[str, ...], tuple[Param, ...]]:
    hands: list[str] = []
    params = []
    for p in declared:
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            raise TypeError(f"{where}: {p.name} must be a named parameter")
        if p.kind is not p.KEYWORD_ONLY:
            # before the `*`: the host's. One that the docstring describes as
            # an argument was meant to stand after it
            if p.name != CALL and p.name in doc.args:
                name = where.rpartition("/")[2]
                raise TypeError(
                    f"{where}: {p.name} stands before the `*`, where the host"
                    " hands things over; an argument of the call stands after"
                    f" it: def {name}({', '.join([*hands, '*', p.name])}, ...)"
                )
            hands.append(p.name)
            continue
        params.append(_parameter(where, p, hints, doc))
    return tuple(hands), tuple(params)


def _fields(where: str, model: type[BaseModel], doc: Doc) -> tuple[Param, ...]:
    if doc.args:
        raise TypeError(
            f"{where}: describe request fields on the model and remove Args:"
        )
    params = []
    for name, info in model.model_fields.items():
        if name in RESERVED:
            raise TypeError(f"{where}: no parameter may be called {name!r}")
        adapter, default, text = _request.describe(f"{where}.{name}", info)
        params.append(Param(name, adapter, default, text, typed=True))
    return tuple(params)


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
    model = _request.model_for(where, declared, hints)
    if model is not None:
        params = _fields(where, model, doc)
        return TypedAction(
            package,
            name,
            tag.tool,
            tag.kinds,
            fn,
            params,
            doc,
            search=tag.search,
            owner=owner,
            model=model,
        )
    hands, params = _parameters(where, declared, hints, doc)
    return Action(
        package,
        name,
        tag.tool,
        tag.kinds,
        fn,
        params,
        doc,
        search=tag.search,
        hands=hands,
        owner=owner,
    )


class _Host(Protocol):
    tools: dict[str, Tool]

    @property
    def host_tools(self) -> list[Tool]: ...


def reflect_package(
    host: _Host,
    name: str,
    plugin: _Plugin,
) -> tuple[dict[str, Action], Action | None]:
    actions: dict[str, Action] = {}
    search: Action | None = None
    for attr, member, tag, owner in _tagged(name, plugin):
        if not tag.search and (tag.tool not in host.tools or tag.tool == SEARCH):
            raise ValueError(
                f"{name}/{attr} is tagged for the tool {tag.tool!r}, which this"
                " host does not have; its tools are "
                + ", ".join(t.name for t in host.host_tools)
            )
        if not tag.search:
            actions[attr] = _reflect(name, attr, member, tag, owner)
        elif search is None:
            search = _reflect(name, attr, member, tag, owner)
        else:
            raise TypeError(f"package {name!r} has two searches; it gets one")
    return actions, search


# Preserve the original import path for callers that serialize these functions.
sorted_by_name.__module__ = "mcp_dispatch.registry"
