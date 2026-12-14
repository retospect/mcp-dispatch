"""Reflect plugin actions and their JSON parameters from signatures and tags."""

from __future__ import annotations

import inspect
import json
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from mcp_dispatch.docs import Doc
from mcp_dispatch.tags import SEARCH, Plugin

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
    text: str  # its line of the docstring's Args section

    @property
    def required(self) -> bool:
        return self.default is _REQUIRED

    def type_text(self) -> str:
        return _type_text(self.adapter.json_schema())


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
    __module__ = "mcp_dispatch.registry"

    name: str
    plugin: Plugin
    doc: Doc
    actions: dict[str, Action]
    search: Action | None = None  # its part of the one search
    skills_dir: Path | None = None  # where its skill files are, if it has any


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


def sorted_by_name(things: Mapping[str, Any]) -> list[Any]:
    return [things[name] for name in sorted(things)]
