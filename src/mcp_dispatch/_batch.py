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

    if isinstance(calls, str):
        calls = _read(calls, form, repairs, f'"{CALLS_KEY}"')
    if isinstance(calls, list):
        calls = [
            _read(one, form, repairs, f"call {n}") if isinstance(one, str) else one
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


def label(arguments: Mapping[str, Any], tool: str = "") -> str:
    """What a call of a batch is called in the report: its path, and on the
    search tool, which takes none, the search."""
    path = arguments.get(PATH_KEY)
    if isinstance(path, str) and path.strip():
        return path.strip()
    return SEARCH_PATH if tool == SEARCH else "(no path)"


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


# Preserve the original import path for callers that serialize these functions.
label.__module__ = "mcp_dispatch.registry"
report.__module__ = "mcp_dispatch.registry"
failed.__module__ = "mcp_dispatch.registry"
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
        prefix = max(
            (
                code
                for code in self.codes
                if value.startswith(code) and re.fullmatch("[0-9]+", value[len(code) :])
            ),
            key=len,
            default=None,
        )

        return self.codes[prefix] if prefix else None

    def route(
        self, item: Mapping[str, Any], resolve: Callable[[str], str | None] | None
    ) -> list[dict[str, Any]]:
        if "path" in item or "kind" in item or "id" not in item:
            return [dict(item)]
        ids = item["id"]
        values = ids if isinstance(ids, list) else [ids]
        hint = 'get {"path":"?"}'
        if not values or len(values) > MAX_CALLS:
            raise DispatchError(BAD_INPUT, f"Pass 1 to {MAX_CALLS} ids", hint=hint)
        calls = []
        for value in values:
            if type(value) not in (str, int) or not str(value).strip():
                raise DispatchError(BAD_INPUT, "Pass a handle or alias", hint=hint)
            handle = str(value)
            kind = self.resolve(handle)
            if kind is None and resolve is not None:
                kind = resolve(handle)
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
) -> Batch | None:
    """The calls of ``{"calls": [...]}``, each to be resolved as if it had
    come alone; ``None`` when the arguments are one call. The list, or a
    call in it, may come as JSON text. ``tool`` is the tool they came on:
    a refusal shows the form of that tool's calls (a search has no path)."""
    batch = parse_batch(arguments, tool) if CALLS_KEY in arguments else None
    if tool != "get":
        return batch
    items = batch.calls if batch else [arguments]
    if not any("path" not in i and "kind" not in i and "id" in i for i in items):
        return batch
    calls: list[Mapping[str, Any]] = [call for item in items for call in route(item)]
    if len(calls) > MAX_CALLS:
        raise DispatchError(
            BAD_INPUT,
            f"Send at most {MAX_CALLS} ids in one call",
            hint="use smaller lists",
        )
    return Batch(calls, batch.repairs if batch else ())


def canonical(
    route: Callable[[Mapping[str, Any]], list[dict[str, Any]]],
    tool: str,
    arguments: Mapping[str, Any],
) -> dict[str, Any]:
    args = dict(arguments)
    if tool == "get" and "path" not in args and "id" in args:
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
