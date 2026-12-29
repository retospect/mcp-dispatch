"""Validate a call and identify the packages that can answer a search."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from mcp_dispatch import calltext, lenient
from mcp_dispatch._guide import Skill, _SkillSearch
from mcp_dispatch._help import several_kinds
from mcp_dispatch._reflection import (
    CALL,
    CALLS_KEY,
    KIND_KEY,
    NO_REPAIR,
    PATH_KEY,
    SEARCH_PATH,
    Action,
    PackageView,
    Param,
    TypedAction,
    sorted_by_name,
)
from mcp_dispatch._tags import SEARCH, Tool
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, UNAVAILABLE, DispatchError

log = logging.getLogger("mcp_dispatch")


@dataclass(frozen=True)
class Help:
    """The answer to a path that ends in ``?``: nothing was called."""

    __module__ = "mcp_dispatch.registry"

    text: str


class _Catalogue(Protocol):
    tools: dict[str, Tool]

    def help(self, path: str) -> str: ...

    def action(self, package: str, name: str) -> Action: ...

    builtin_skills: str | None

    @property
    def packages(self) -> Mapping[str, PackageView]: ...

    @property
    def skills(self) -> dict[str, Skill]: ...


def route(
    registry: _Catalogue, tool: str, args: dict[str, Any]
) -> Help | Action | None:
    """Take the path out of args and return the target, or None for a search."""
    if CALLS_KEY in args:
        raise DispatchError(
            BAD_INPUT,
            f'a call inside "{CALLS_KEY}" is one call: it cannot hold'
            f' "{CALLS_KEY}" itself',
        )
    if tool not in registry.tools:
        raise ValueError(f"this host has no tool {tool!r}")
    path = args.pop(PATH_KEY, None)
    if tool == SEARCH:
        return _on_search(registry, path, args)
    if not isinstance(path, str) or not path.strip():
        raise DispatchError(
            BAD_INPUT,
            'a call needs a "path": "<package>/<action>"',
            hint='the path "?" lists what is installed',
        )
    path = path.strip()
    if path.endswith("?"):
        return Help(registry.help(path[:-1]))
    if path == SEARCH_PATH and SEARCH in registry.tools:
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
    action = registry.action(parts[0], parts[1])
    _through(tool, action.path, action.tool)
    return action


def _on_search(registry: _Catalogue, path: Any, args: dict[str, Any]) -> Help | None:
    """A call on the search tool. It takes no path: the one use of a path
    there is help. An action's path is told which tool it goes through."""
    if path is None:
        return None
    text = path.strip() if isinstance(path, str) else ""
    if text.endswith("?"):
        return Help(registry.help(text[:-1]))
    package, _, name = text.partition("/")
    found = registry.packages.get(package)
    action = found.actions.get(name) if found is not None else None
    if action is not None:
        _through(SEARCH, action.path, action.tool)
    send = args or {"q": "<words>"}
    raise DispatchError(
        BAD_INPUT,
        f"the `{SEARCH}` tool takes no path",
        hint="nothing was done; send " + calltext.render(SEARCH, send),
    )


def _through(tool: str, path: str, right: str) -> None:
    if tool != right:
        raise DispatchError(
            BAD_INPUT,
            f"{path} goes through the `{right}` tool, not `{tool}`",
            hint=f"nothing was done; send the same call with `{right}`",
        )


def _single_kind(kind: Any, args: Mapping[str, Any], searchers: list[Action]) -> str:
    if not isinstance(kind, str) or not kind.strip():
        raise DispatchError(
            BAD_INPUT,
            f'`{KIND_KEY}` is one kind, e.g. "note"',
            hint="for several kinds send several calls: " + several_kinds(searchers),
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
            {**rest, KIND_KEY: one.strip()} for one in kind.split(",") if one.strip()
        ]
        raise DispatchError(
            BAD_INPUT,
            f"`{KIND_KEY}` names one kind, not several",
            hint="nothing was done; send one call for each kind: "
            + calltext.render(SEARCH, {CALLS_KEY: several}),
        )
    return key


def for_kind(
    registry: _Catalogue, kind: Any, args: Mapping[str, Any], searchers: list[Action]
) -> list[Action]:
    key = _single_kind(kind, args, searchers)
    # a kind that a package names is that package's, also the skills'
    # where no plugin ships one: the answer is then that there are none
    named = [
        p.search
        for p in sorted_by_name(registry.packages)
        if p.search is not None and key in p.search.kinds
    ]
    if len(named) > 1 and not registry.skills:
        # a plugin finds this kind itself: the built-in package has
        # nothing to add where no skill file is installed
        named = [a for a in named if a.package != registry.builtin_skills]
    chosen = named or [a for a in searchers if not a.kinds]
    if not chosen:
        kinds = [k for a in searchers for k in a.kinds]
        raise DispatchError(
            NOT_FOUND,
            f"nothing installed here finds the kind {kind!r}",
            hint="kinds: " + ", ".join(kinds) if kinds else None,
        )
    return chosen


def _request(action: TypedAction, args: Mapping[str, Any]) -> BaseModel:
    """Keep unknown-key rejection independent of the model's extra policy."""
    known = {p.name for p in action.params}
    problems = [f"unknown argument `{name}`" for name in args if name not in known]
    if not problems:
        try:
            return action.model.model_validate(args)
        except ValidationError as exc:
            for error in exc.errors(include_url=False):
                name = ".".join(str(item) for item in error["loc"]) or "request"
                problems.append(f"`{name}`: {error['msg']}")
    raise DispatchError(
        BAD_INPUT,
        f"{action.path}: " + "; ".join(problems),
        hint=f'{action.signature()}; the path "{action.path}?" explains them',
    )


def arguments(
    action: Action, args: Mapping[str, Any]
) -> tuple[dict[str, Any] | BaseModel, tuple[str, ...]]:
    if isinstance(action, TypedAction):
        return _request(action, args), ()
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
    return out, tuple(repairs)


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


def handed(action: Action, call: Any) -> list[Any]:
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


class _Bound(Protocol):
    @property
    def action(self) -> Action: ...

    @property
    def repairs(self) -> tuple[str, ...]: ...


class _SearchRegistry[B](_Catalogue, Protocol):
    _skill_search: _SkillSearch

    def searchers(self) -> list[Action]: ...

    def bind_search(self, action: Action, args: Mapping[str, Any]) -> B: ...


def resolve_search[Bound: _Bound](
    self: _SearchRegistry[Bound], args: dict[str, Any]
) -> Bound:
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
        bound = _unasked_skills(self, bound, args.get("q"))
        if not bound and refusal is not None:
            raise refusal
    else:
        chosen = for_kind(self, kind, args, searchers)
        bound = [self.bind_search(action, args) for action in chosen]
    if len(bound) == 1:
        return bound[0]
    # Share the first operation without repeating validation or lookup.
    first = copy(bound[0])
    object.__setattr__(first, "others", tuple(bound[1:]))
    repairs = tuple(r for one in bound for r in one.repairs)
    object.__setattr__(first, "repairs", repairs)
    return first


def _unasked_skills[Bound: _Bound](
    self: _SearchRegistry[Bound], bound: list[Bound], q: Any
) -> list[Bound]:
    """Word-only hosts can choose the answering packages during binding.
    Matching by meaning waits until the bound search actually runs."""
    skills = [b for b in bound if b.action.package == self.builtin_skills]
    if len(bound) == 1 or not skills or not self._skill_search.words_only:
        return bound
    if not self._skill_search.matches(
        self.skills.values(), q if isinstance(q, str) else "", beside=True
    )[0]:
        return [b for b in bound if b.action.package != self.builtin_skills]
    return bound
