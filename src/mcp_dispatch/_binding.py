"""Validate a call and identify the packages that can answer a search."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from copy import copy
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ValidationError

from mcp_dispatch import _reflection as _ref
from mcp_dispatch import calltext, lenient
from mcp_dispatch._guide import Skill, _SkillSearch
from mcp_dispatch._help import several_kinds
from mcp_dispatch._reflection import Action, PackageView, Param, TypedAction
from mcp_dispatch._tags import SEARCH, Tool
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, UNAVAILABLE, DispatchError

CALL, CALLS_KEY, KIND_KEY = _ref.CALL, _ref.CALLS_KEY, _ref.KIND_KEY
NO_REPAIR, PATH_KEY, SEARCH_PATH = _ref.NO_REPAIR, _ref.PATH_KEY, _ref.SEARCH_PATH
sorted_by_name = _ref.sorted_by_name

log = logging.getLogger("mcp_dispatch")


@dataclass(frozen=True)
class Help:
    """The answer to a path that ends in ``?``: nothing was called."""

    __module__ = "mcp_dispatch.registry"

    text: str


class _Catalogue(Protocol):
    tools: dict[str, Tool]
    read_tool: str
    builtin_skills: str | None

    def help(self, path: str) -> str: ...
    def action(self, package: str, name: str) -> Action: ...
    @property
    def packages(self) -> Mapping[str, PackageView]: ...
    @property
    def skills(self) -> dict[str, Skill]: ...


def route(
    registry: _Catalogue, tool: str, args: dict[str, Any]
) -> Help | Action | None:
    """Take the path out of args and return the target, or None for a search."""
    if CALLS_KEY in args:
        msg = f'a call inside "{CALLS_KEY}" is one call: it cannot hold "{CALLS_KEY}" itself'
        raise DispatchError(BAD_INPUT, msg)
    if tool not in registry.tools:
        raise ValueError(f"this host has no tool {tool!r}")
    path = args.pop(PATH_KEY, None)
    if tool == SEARCH:
        return _on_search(registry, path, args)
    list_hint = 'the path "?" lists what is installed'
    if not isinstance(path, str) or not path.strip():
        msg = 'a call needs a "path": "<package>/<action>"'
        raise DispatchError(BAD_INPUT, msg, hint=list_hint)
    path = path.strip()
    if path.endswith("?"):
        return Help(registry.help(path[:-1]))
    if path == SEARCH_PATH and SEARCH in registry.tools:
        msg = f"the search is a tool of its own, `{SEARCH}`, not a path of `{tool}`"
        hint = "nothing was done; send " + calltext.render(SEARCH, args)
        raise DispatchError(BAD_INPUT, msg, hint=hint)
    parts = path.split("/")
    if len(parts) != 2 or not all(parts):
        msg = f'a path is "<package>/<action>", not {path!r}'
        raise DispatchError(BAD_INPUT, msg, hint=list_hint)
    action = registry.action(parts[0], parts[1])
    _through(tool, action.path, action.tool)
    return action


def _on_search(registry: _Catalogue, path: Any, args: dict[str, Any]) -> Help | None:
    """Route a search-tool call (no path except ``?`` help)."""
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
    hint = "nothing was done; send " + calltext.render(SEARCH, args or {"q": "<words>"})
    raise DispatchError(BAD_INPUT, f"the `{SEARCH}` tool takes no path", hint=hint)


def _through(tool: str, path: str, right: str) -> None:
    if tool != right:
        msg = f"{path} goes through the `{right}` tool, not `{tool}`"
        hint = f"nothing was done; send the same call with `{right}`"
        raise DispatchError(BAD_INPUT, msg, hint=hint)


def _single_kind(kind: Any, args: Mapping[str, Any], searchers: list[Action]) -> str:
    if not isinstance(kind, str) or not kind.strip():
        hint = "for several kinds send several calls: " + several_kinds(searchers)
        raise DispatchError(
            BAD_INPUT, f'`{KIND_KEY}` is one kind, e.g. "note"', hint=hint
        )
    key = kind.strip().lower()
    rest = {k: v for k, v in args.items() if k != KIND_KEY}
    if key in ("*", "all", "any"):
        msg = f"`{KIND_KEY}` names one kind; without it every kind is searched"
        hint = "nothing was done; send " + calltext.render(SEARCH, rest)
        raise DispatchError(BAD_INPUT, msg, hint=hint)
    if "," in key:
        several = [{**rest, KIND_KEY: o.strip()} for o in kind.split(",") if o.strip()]
        hint = "nothing was done; send one call for each kind: " + calltext.render(
            SEARCH, {CALLS_KEY: several}
        )
        raise DispatchError(
            BAD_INPUT, f"`{KIND_KEY}` names one kind, not several", hint=hint
        )
    return key


def _no_search_hint(reg: _Catalogue, pkg: PackageView) -> str | None:
    if reg.read_tool not in reg.tools:
        return None
    reads = [
        a.path
        for a in sorted_by_name(pkg.actions)
        if a.tool in reg.tools and not reg.tools[a.tool].writes
    ]
    call = calltext.render(reg.read_tool, {PATH_KEY: f"{pkg.name}/?"})
    base = f"{call} lists its calls"
    return f"{base} (read actions: {', '.join(reads)})" if reads else base


def for_kind(
    registry: _Catalogue, kind: Any, args: Mapping[str, Any], searchers: list[Action]
) -> list[Action]:
    key = _single_kind(kind, args, searchers)
    named = [
        p.search
        for p in sorted_by_name(registry.packages)
        if p.search and key in p.search.kinds
    ]
    if len(named) > 1 and not registry.skills:
        named = [a for a in named if a.package != registry.builtin_skills]
    chosen = named or [a for a in searchers if not a.kinds]
    if not chosen:
        if (pkg := registry.packages.get(key)) is not None and pkg.search is None:
            hint = _no_search_hint(registry, pkg)
            raise DispatchError(NOT_FOUND, f"{key} has no search of its own", hint=hint)
        kinds = [k for a in searchers for k in a.kinds]
        found_hint = "kinds: " + ", ".join(kinds) if kinds else None
        msg = f"nothing installed here finds the kind {kind!r}"
        raise DispatchError(NOT_FOUND, msg, hint=found_hint)
    return chosen


def _repair_args(
    args: Mapping[str, Any], exc: ValidationError
) -> tuple[dict[str, Any], list[str]] | None:
    updated, repairs, changed = dict(args), [], False
    for name in {str(e["loc"][0]) for e in exc.errors(include_url=False) if e["loc"]}:
        val = updated.get(name)
        if isinstance(val, str) and val.lstrip()[:1] in ("[", "{"):
            try:
                updated[name], note = lenient.loads(val)
            except ValueError:
                continue
            changed = True
            if note:
                repairs.append(f"`{name}` ({', '.join(note)})")
    return (updated, repairs) if changed else None


def _id_list_hint(action: Action, args: Mapping[str, Any], problems: list[str]) -> str:
    ids = args.get("id")
    if (
        not action.search
        and isinstance(ids, list)
        and 0 < len(ids) <= _ref.MAX_CALLS
        and any(p.startswith("`id`:") for p in problems)
    ):
        rest = {k: v for k, v in args.items() if k != "id"}
        calls = [{PATH_KEY: action.path, "id": one, **rest} for one in ids]
        rendered = calltext.render(action.tool, {CALLS_KEY: calls})
        return f"send one call per id: {rendered}"
    return f'{action.signature()}; the path "{action.path}?" explains them'


def _request(
    action: TypedAction, args: Mapping[str, Any]
) -> tuple[BaseModel, tuple[str, ...]]:
    """Keep unknown-key rejection independent of the model's extra policy."""
    known = {p.name for p in action.params}
    problems = [f"unknown argument `{name}`" for name in args if name not in known]
    if not problems:
        try:
            return action.model.model_validate(args), ()
        except ValidationError as exc:
            if (rep := _repair_args(args, exc)) is not None:
                try:
                    return action.model.model_validate(rep[0]), tuple(rep[1])
                except ValidationError as second:
                    exc = second
            for err in exc.errors(include_url=False):
                loc = ".".join(map(str, err["loc"])) or "request"
                problems.append(f"`{loc}`: {err['msg']}")
    msg = f"{action.path}: " + "; ".join(problems)
    raise DispatchError(BAD_INPUT, msg, hint=_id_list_hint(action, args, problems))


def arguments(
    action: Action, args: Mapping[str, Any]
) -> tuple[dict[str, Any] | BaseModel, tuple[str, ...]]:
    if isinstance(action, TypedAction):
        return _request(action, args)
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
            hint=_id_list_hint(action, args, problems),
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
