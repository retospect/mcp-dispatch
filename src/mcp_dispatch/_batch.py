"""Decode batches and combine their answers in the order sent."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from mcp_dispatch import lenient
from mcp_dispatch._reflection import CALLS_KEY, MAX_CALLS, PATH_KEY
from mcp_dispatch._tags import SEARCH
from mcp_dispatch.errors import BAD_INPUT, DispatchError


@dataclass(frozen=True)
class Batch:
    """Several calls that came in one."""

    __module__ = "mcp_dispatch.registry"

    calls: list[Mapping[str, Any]]
    repairs: tuple[str, ...] = ()


def _read(text: str, form: str, repairs: list[str], what: str) -> Any:
    try:
        value, repaired = lenient.loads(text)
    except ValueError as exc:
        raise DispatchError(BAD_INPUT, f"{what} is not JSON: {exc}", hint=form) from exc
    if repaired:
        repairs.append(f"{what} ({', '.join(repaired)})")
    return value


def parse_batch(arguments: Mapping[str, Any], tool: str) -> Batch:
    own, first = (
        ('"q"', '"q": "<words>"')
        if tool == SEARCH
        else (f'"{PATH_KEY}"', f'"{PATH_KEY}": "<package>/<action>"')
    )
    form = f'{{"{CALLS_KEY}": [{{{first}, ...}}, ...]}}'
    if len(arguments) > 1:
        msg = f'"{CALLS_KEY}" stands alone: each call inside it has its own {own} and arguments'
        raise DispatchError(BAD_INPUT, msg, hint=form)
    calls = arguments[CALLS_KEY]
    repairs: list[str] = []
    if isinstance(calls, str):
        calls = _read(calls, form, repairs, f'"{CALLS_KEY}"')
    if isinstance(calls, list):
        calls = [
            _read(o, form, repairs, f"call {n}") if isinstance(o, str) else o
            for n, o in enumerate(calls, 1)
        ]
    if (
        not isinstance(calls, list)
        or not calls
        or not all(isinstance(o, Mapping) for o in calls)
    ):
        raise DispatchError(
            BAD_INPUT, f'"{CALLS_KEY}" is a list of one or more calls', hint=form
        )
    if len(calls) > MAX_CALLS:
        msg = f"{len(calls)} calls in one; the limit is {MAX_CALLS}"
        raise DispatchError(
            BAD_INPUT, msg, hint="nothing was done; send them in smaller lists"
        )
    return Batch(calls, tuple(repairs))


_REPAIRED = "note: JSON sent as text was repaired: "


def repaired(repairs: tuple[str, ...], answer: str) -> str:
    """An answer led by what was repaired to read the call, if anything was."""
    if not repairs:
        return answer
    return (
        f"{_REPAIRED}{'; '.join(repairs)}."
        " Check that the call below did what you meant.\n" + answer
    )


# Preserve the original import path for callers that serialize this function.
repaired.__module__ = "mcp_dispatch.registry"


class GetRoutes:
    """Resolve unqualified read identifiers before checking any path permissions."""

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}
        self.schemes: dict[str, str] = {}

    def add(self, kind: str, codes: Sequence[str], schemes: Sequence[str]) -> None:
        entries = [(self.codes, codes), (self.schemes, schemes)]
        for table, names in entries:
            if isinstance(names, str):
                raise ValueError("Supply codes and schemes as sequences of names")
            for name in names:
                if not re.fullmatch(r"[a-z][a-z0-9+._-]*", name):
                    raise ValueError(f"Invalid get prefix {name!r} for {kind}")
                if table.get(name, kind) != kind:
                    raise ValueError(f"Duplicate get prefix {name!r} for {kind}")
        for table, names in entries:
            table.update(dict.fromkeys(names, kind))

    def resolve(self, value: str) -> str | None:
        scheme, colon, rest = value.partition(":")
        if colon:
            return self.schemes.get(scheme.lower()) if rest else None
        matches = (
            c for c in self.codes if value.startswith(c) and value[len(c) :].isdigit()
        )
        prefix = max(matches, key=len, default=None)
        return self.codes[prefix] if prefix else None

    def route(
        self,
        item: Mapping[str, Any],
        resolve: Callable[[str], str | None] | None,
        *,
        read_tool: str = "get",
    ) -> list[dict[str, Any]]:
        if "path" in item or "kind" in item or "id" not in item:
            return [dict(item)]
        ids = item["id"]
        values = ids if isinstance(ids, list) else [ids]
        hint = f'{read_tool} {{"path":"?"}}'
        if not values or len(values) > MAX_CALLS:
            raise DispatchError(BAD_INPUT, f"Pass 1 to {MAX_CALLS} ids", hint=hint)
        calls = []
        for value in values:
            if type(value) not in (str, int) or not str(value).strip():
                raise DispatchError(BAD_INPUT, "Pass a handle or alias", hint=hint)
            handle = str(value)
            kind = self.resolve(handle) or (resolve(handle) if resolve else None)
            if not kind:
                raise DispatchError(
                    BAD_INPUT, "Unknown id. Supply its explicit get path", hint=hint
                )
            calls.append({**item, "id": value, "path": f"{kind}/get"})
        return calls


def batch(
    route: Callable[[Mapping[str, Any]], list[dict[str, Any]]],
    arguments: Mapping[str, Any],
    tool: str = "",
    *,
    read_tool: str = "get",
) -> Batch | None:
    """Expand explicit batches and mixed get reads in request order."""
    parsed = parse_batch(arguments, tool) if CALLS_KEY in arguments else None
    if tool != read_tool:
        return parsed
    items = parsed.calls if parsed else [arguments]
    if not any("path" not in i and "kind" not in i and "id" in i for i in items):
        return parsed
    calls: list[Mapping[str, Any]] = [c for item in items for c in route(item)]
    if len(calls) > MAX_CALLS:
        raise DispatchError(
            BAD_INPUT,
            f"Send at most {MAX_CALLS} ids in one call",
            hint="use smaller lists",
        )
    return Batch(calls, parsed.repairs if parsed else ())


def canonical(
    route: Callable[[Mapping[str, Any]], list[dict[str, Any]]],
    tool: str,
    arguments: Mapping[str, Any],
    *,
    read_tool: str = "get",
) -> dict[str, Any]:
    args = dict(arguments)
    if tool == read_tool and "path" not in args and "id" in args:
        routed = route(args)
        if len(routed) != 1:
            raise DispatchError(
                BAD_INPUT,
                "Resolve each id through Registry.batch",
                hint="use Dispatch.execute",
            )
        args = routed[0]
    return args


@dataclass
class GetScope:
    """Only authorized requests share visited neighbors, never successive calls."""

    foci: frozenset[str]
    visited: set[str]


_current: ContextVar[GetScope | None] = ContextVar("current_get", default=None)


@contextmanager
def get_scope(foci: Sequence[str]) -> Iterator[GetScope]:
    """Hosts with custom execution install this scope after authorization."""
    state = GetScope(frozenset(foci), set())
    token = _current.set(state)
    try:
        yield state
    finally:
        _current.reset(token)


def current_get() -> GetScope | None:
    """The authorized foci and visited neighbors for this request, if any."""
    return _current.get()
