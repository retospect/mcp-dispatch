"""CLI call parsing and single-request execution without an MCP server."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any

from mcp_dispatch._execution import Host, Outcome, execute, local_host
from mcp_dispatch._render import render
from mcp_dispatch._scope import scoped
from mcp_dispatch.errors import BAD_INPUT, DispatchError
from mcp_dispatch.registry import PATH_KEY, Bound, Registry

__all__ = ["answer", "arguments", "help_text", "outcome", "render"]

#: what a host does with one checked call: it answers with its text
Run = Callable[[Bound], str]

FORM = (
    "a call is written <tool> [<path>] [<key>=<value> ...], e.g."
    " create shelf/add title=Dune, or with its JSON as an example shows it:"
    """ create '{"path": "shelf/add", "title": "Dune"}'"""
)


def _finite(raw: str) -> float:
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"number out of range {raw!r}")
    return val


def _check_depth(root: Any, limit: int = 128) -> None:
    stack: list[tuple[Any, int]] = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict | list):
            if depth + 1 > limit:
                raise ValueError("nesting is too deep")
            children = node.values() if isinstance(node, dict) else node
            stack.extend((v, depth + 1) for v in children)


def _parse_json(text: str) -> dict[str, Any]:
    def no_const(name: str) -> Any:
        raise ValueError(f"{name} is not a JSON value")

    try:
        found = json.loads(text, parse_constant=no_const, parse_float=_finite)
        _check_depth(found)
    except (ValueError, RecursionError) as exc:
        raise DispatchError(
            BAD_INPUT, f"the call is not JSON: {exc}", hint=FORM
        ) from exc
    if not isinstance(found, dict):
        raise DispatchError(BAD_INPUT, "the call must be one JSON object", hint=FORM)
    return dict(found)


def arguments(words: Sequence[str]) -> dict[str, Any]:
    """The arguments of a call from the words of a command line."""
    if len(words) == 1 and words[0].lstrip().startswith("{"):
        return _parse_json(words[0])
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
    """Render a request and report success only if every position succeeded."""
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


def help_text(
    registry: Registry,
    path: str,
    *,
    host: Host,
    exact: bool = False,
    width: int = 100,
) -> str:
    """Render scoped help text for ``path`` in exact or terminal form."""
    view = scoped(registry, host.visible)
    return view.help(path) if exact else view.terminal_help(path, width)
