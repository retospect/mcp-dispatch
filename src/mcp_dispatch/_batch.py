"""Decode batches and combine their answers in the order sent."""

from __future__ import annotations

from collections.abc import Mapping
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
