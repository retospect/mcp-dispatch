"""Decode batches and combine their answers in the order sent."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from mcp_dispatch import lenient
from mcp_dispatch._reflection import CALLS_KEY, MAX_CALLS, PATH_KEY, SEARCH_PATH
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
    if not (
        isinstance(calls, list) and calls and all(isinstance(o, Mapping) for o in calls)
    ):
        msg = f'"{CALLS_KEY}" is a list of one or more calls'
        raise DispatchError(BAD_INPUT, msg, hint=form)
    if len(calls) > MAX_CALLS:
        msg = f"{len(calls)} calls in one; the limit is {MAX_CALLS}"
        hint = "nothing was done; send them in smaller lists"
        raise DispatchError(BAD_INPUT, msg, hint=hint)
    return Batch(calls, tuple(repairs))


_REPAIRED = "note: JSON sent as text was repaired: "


def label(arguments: Mapping[str, Any], tool: str = "") -> str:
    """Batch item label: path, or search on the search tool."""
    path = arguments.get(PATH_KEY)
    if isinstance(path, str) and path.strip():
        return path.strip()
    return SEARCH_PATH if tool == SEARCH else "(no path)"


def failed(answer: str) -> bool:
    """Whether a rendered text answer starts with an error."""
    body = answer.partition("\n")[2] if answer.startswith(_REPAIRED) else answer
    return body.startswith("[error:")


def report(answers: list[tuple[str, str]]) -> str:
    """Format (label, answer) pairs in request order."""
    lost = [n for n, (_, text) in enumerate(answers, 1) if failed(text)]
    many = "1 call" if len(answers) == 1 else f"{len(answers)} calls, each on its own"
    head = f"{many}: {len(answers) - len(lost)} ok"
    if lost:
        more = " A failed call did not stop or undo the others."
        tail = more if len(answers) > 1 else ""
        head += f", {len(lost)} failed ({', '.join(map(str, lost))}).{tail}"
    else:
        head += "."
    rows = [f"[{n}] {name}\n{t}" for n, (name, t) in enumerate(answers, 1)]
    return "\n\n".join([head, *rows])


def repaired(repairs: tuple[str, ...], answer: str) -> str:
    """Prefix an answer with any JSON repairs performed."""
    if not repairs:
        return answer
    note = f"{_REPAIRED}{'; '.join(repairs)}."
    return f"{note} Check that the call below did what you meant.\n{answer}"


label.__module__ = report.__module__ = failed.__module__ = "mcp_dispatch.registry"
repaired.__module__ = "mcp_dispatch.registry"


class GetRoutes:
    """Resolve unqualified read identifiers before checking any path permissions."""

    def __init__(self) -> None:
        self.codes: dict[str, str] = {}
        self.schemes: dict[str, str] = {}

    def add(
        self,
        kind: str,
        codes: Sequence[str],
        schemes: Sequence[str],
        *,
        commit: bool = True,
    ) -> None:
        for table, names in ((self.codes, codes), (self.schemes, schemes)):
            if isinstance(names, str):
                raise ValueError("Supply codes and schemes as sequences of names")
            for name in names:
                if not re.fullmatch(r"[a-z][a-z0-9+._-]*", name):
                    raise ValueError(f"Invalid get prefix {name!r} for {kind}")
                if table.get(name, kind) != kind:
                    raise ValueError(f"Duplicate get prefix {name!r} for {kind}")
        if commit:
            self.codes.update(dict.fromkeys(codes, kind))
            self.schemes.update(dict.fromkeys(schemes, kind))

    def resolve(self, value: str) -> str | None:
        scheme, colon, rest = value.partition(":")
        if colon:
            return self.schemes.get(scheme.lower()) if rest else None
        matches = (
            c for c in self.codes if value.startswith(c) and value[len(c) :].isdigit()
        )
        prefix = max(matches, key=len, default=None)
        return self.codes[prefix] if prefix else None

    def route_each(
        self,
        item: Mapping[str, Any],
        resolve: Callable[[str], str | None] | None,
        *,
        read_tool: str = "get",
        allowed: Callable[[str], bool] | None = None,
    ) -> list[dict[str, Any] | DispatchError]:
        if not _bare_get(item):
            return [dict(item)]
        ids = item["id"]
        values = ids if isinstance(ids, list) else [ids]
        hint = f'{read_tool} {{"path":"?"}}'
        if not values or len(values) > MAX_CALLS:
            raise DispatchError(BAD_INPUT, f"Pass 1 to {MAX_CALLS} ids", hint=hint)
        out: list[dict[str, Any] | DispatchError] = []
        for v in values:
            if type(v) not in (str, int) or not str(v).strip():
                out.append(
                    DispatchError(BAD_INPUT, "Pass a handle or alias", hint=hint)
                )
                continue
            key = str(v)
            try:
                kind = self.resolve(key) or (resolve(key) if resolve else None)
            except DispatchError as exc:
                out.append(exc)
                continue
            if kind and (allowed is None or allowed(kind)):
                out.append({**item, "id": v, "path": f"{kind}/get"})
            else:
                msg = "Unknown id. Supply its explicit get path"
                out.append(DispatchError(BAD_INPUT, msg, hint=hint))
        return out


def _bare_get(item: Mapping[str, Any]) -> bool:
    return "path" not in item and "kind" not in item and "id" in item


def expand_batch(
    route_each: Callable[[Mapping[str, Any]], Sequence[dict[str, Any] | DispatchError]],
    arguments: Mapping[str, Any],
    tool: str = "",
    *,
    read_tool: str = "get",
) -> tuple[list[Mapping[str, Any] | DispatchError], tuple[str, ...]]:
    """Expand explicit batches and mixed get reads, preserving per-item refusals."""
    parsed = parse_batch(arguments, tool) if CALLS_KEY in arguments else None
    items, repairs = (parsed.calls, parsed.repairs) if parsed else ([arguments], ())
    if tool != read_tool or not any(_bare_get(i) for i in items):
        return list(items), repairs
    calls: list[Mapping[str, Any] | DispatchError] = [
        c for i in items for c in route_each(i)
    ]
    if len(calls) > MAX_CALLS:
        msg = f"Send at most {MAX_CALLS} ids in one call"
        raise DispatchError(BAD_INPUT, msg, hint="use smaller lists")
    return calls, repairs


def batch(
    route: Callable[[Mapping[str, Any]], list[dict[str, Any]]],
    arguments: Mapping[str, Any],
    tool: str = "",
    *,
    read_tool: str = "get",
) -> Batch | None:
    """Expand explicit batches and mixed get reads in request order."""
    if CALLS_KEY not in arguments and (tool != read_tool or not _bare_get(arguments)):
        return None
    calls, repairs = expand_batch(route, arguments, tool, read_tool=read_tool)
    return Batch(calls, repairs)  # type: ignore[arg-type]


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
            msg = "Resolve each id through Registry.batch"
            raise DispatchError(BAD_INPUT, msg, hint="use Dispatch.execute")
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
