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
from contextlib import nullcontext
from typing import Any

from mcp_dispatch._execution import Host, Outcome, execute, local_host
from mcp_dispatch._render import render
from mcp_dispatch.errors import BAD_INPUT, DispatchError
from mcp_dispatch.registry import PATH_KEY, Bound, Registry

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


def _request(run: Run | None, host: Host | None) -> Host:
    if host is not None:
        if run is not None:
            raise ValueError("Supply the request host without a text callback.")
        return host
    if run is None:
        return local_host(lambda: nullcontext(None))

    def invoke(bound: Bound) -> Outcome:
        try:
            payload = run(bound)
        except DispatchError as exc:
            return Outcome("refused", exc.render(), error=exc.code, retry="fix")
        if bound.tool.writes:
            return Outcome("unknown", payload, retry="reconcile")
        return Outcome("read", payload)

    return Host(lambda tool, path: True, lambda bound: None, invoke)


def outcome(
    registry: Registry,
    tool: str,
    arguments: Mapping[str, Any],
    run: Run | None = None,
    *,
    host: Host | None = None,
) -> tuple[str, bool]:
    """Render a request and report success only if every position succeeded.

    A legacy text callback can supply a read. Use a scoped host for writes
    so it can confirm each commit with a receipt.
    """
    results = execute(registry, tool, arguments, host=_request(run, host))
    shown = render(results)
    return shown.text, shown.success


def answer(
    registry: Registry,
    tool: str,
    arguments: Mapping[str, Any],
    run: Run | None = None,
    *,
    host: Host | None = None,
) -> str:
    """The rendered decisions and payloads of a single request."""
    return outcome(registry, tool, arguments, run, host=host)[0]
