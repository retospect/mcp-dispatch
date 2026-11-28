"""A call made without a client: the same tools, paths and arguments, from a
command line or a test.

    mcp-dispatch call create shelf/add title=Dune author="Frank Herbert"
    mcp-dispatch call search q=herbert t=book
    mcp-dispatch call create '{"path": "shelf/add", "title": "Dune"}'

``answer`` is what the tools of an MCP server do with a call (mcp_tools.py),
without the server: one call or a list of them, help for a path that ends in
``?``, a refusal as ``[error:Code] ...``.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from mcp_dispatch.errors import BAD_INPUT, DispatchError
from mcp_dispatch.registry import (
    PATH_KEY,
    Bound,
    Help,
    Registry,
    failed,
    label,
    repaired,
    report,
)

#: what a host does with one checked call: it answers with its text
Run = Callable[[Bound], str]

FORM = (
    "a call is written <tool> [<path>] [<key>=<value> ...], e.g."
    " create shelf/add title=Dune, or with its JSON as an example shows it:"
    """ create '{"path": "shelf/add", "title": "Dune"}'"""
)


def arguments(words: Sequence[str]) -> dict[str, Any]:
    """The arguments of a call from the words of a command line.

    Either one JSON object, the call as an example writes it; or the path,
    if the tool takes one, and ``key=value`` words. A value is passed on as
    its text: the action's type hints turn ``5`` into a number, ``true``
    into a yes, and ``["a", "b"]`` into a list. ``DispatchError`` for words
    that are neither.
    """
    if len(words) == 1 and words[0].lstrip().startswith("{"):
        try:
            found = json.loads(words[0])
        except ValueError as exc:
            raise DispatchError(
                BAD_INPUT, f"the call is not JSON: {exc}", hint=FORM
            ) from exc
        return dict(found)
    out: dict[str, Any] = {}
    for n, word in enumerate(words):
        key, sign, value = word.partition("=")
        if not sign and n == 0:
            out[PATH_KEY] = word
        elif not sign or not key:
            raise DispatchError(BAD_INPUT, f"{word!r} is not <key>=<value>", hint=FORM)
        elif key in out:
            raise DispatchError(BAD_INPUT, f"`{key}` is given twice", hint=FORM)
        else:
            out[key] = value
    return out


def outcome(
    registry: Registry, tool: str, arguments: Mapping[str, Any], run: Run | None = None
) -> tuple[str, bool]:
    """What a call on ``tool`` is answered with, and whether it went well:
    for a list of calls, whether every one did. See :func:`answer`."""
    if tool not in registry.tools:
        raise ValueError(
            f"this host has no tool {tool!r}; its tools are "
            + ", ".join(registry.tools)
        )
    run = run or (lambda bound: bound.run(None))

    def one(item: Mapping[str, Any]) -> str:
        try:
            found = registry.resolve(tool, item)
            if isinstance(found, Help):
                return found.text
            try:
                said = run(found)
            except DispatchError as exc:
                said = exc.render()
            return repaired(found.repairs, said)
        except DispatchError as exc:
            return exc.render()

    try:
        batch = registry.batch(arguments, tool)
    except DispatchError as exc:
        return exc.render(), False
    if batch is None:
        said = one(arguments)
        return said, not failed(said)
    answers = [(label(item, tool), one(item)) for item in batch.calls]
    well = not any(failed(said) for _, said in answers)
    return repaired(batch.repairs, report(answers)), well


def answer(
    registry: Registry, tool: str, arguments: Mapping[str, Any], run: Run | None = None
) -> str:
    """What a call on ``tool`` is answered with, as text.

    ``run(bound)`` makes one checked call and answers with its text: a host
    opens its transaction there and hands its actions what they get as
    ``call`` (``bound.run(<that>)``). Left out, actions get ``None``. A
    ``DispatchError`` is answered as ``[error:Code] ...``; any other
    exception is the caller's. ``ValueError`` for a tool the host does not
    have.
    """
    return outcome(registry, tool, arguments, run)[0]
