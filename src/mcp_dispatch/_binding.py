"""Validate a call and identify the packages that can answer a search."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import ValidationError

from mcp_dispatch import calltext, lenient
from mcp_dispatch._help import several_kinds
from mcp_dispatch._reflection import (
    CALL,
    CALLS_KEY,
    KIND_KEY,
    NO_REPAIR,
    Action,
    Package,
    Param,
    sorted_by_name,
)
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, UNAVAILABLE, DispatchError
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import SEARCH

log = logging.getLogger("mcp_dispatch")


class _Catalogue(Protocol):
    builtin_skills: str | None

    @property
    def packages(self) -> dict[str, Package]: ...

    @property
    def skills(self) -> dict[str, Skill]: ...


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


def arguments(
    action: Action, args: Mapping[str, Any]
) -> tuple[dict[str, Any], tuple[str, ...]]:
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
