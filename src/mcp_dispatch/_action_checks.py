"""Check each advertised argument and bind the example to the declared action."""

from __future__ import annotations

import json

from mcp_dispatch.errors import DispatchError
from mcp_dispatch.registry import KIND_KEY, Action, Param, Registry


def location(action: Action) -> str:
    if action.search:
        return f"{action.package}: the search ({action.name})"
    return action.path


def _needs_example(p: Param) -> bool:
    """A fixed set of values is listed by the help itself and a yes/no
    argument has two; every other argument shows an example."""
    schema = p.adapter.json_schema()
    options = [s for s in schema.get("anyOf", [schema]) if s.get("type") != "null"]
    return not all(
        "enum" in s or "const" in s or s.get("type") == "boolean" for s in options
    )


def example(registry: Registry, action: Action) -> list[str]:
    where = location(action)
    path = "" if action.search else f'"path": "{action.path}", '
    form = f"{action.tool} {{{path}...}}"
    try:
        found = list(registry.example_calls(action.doc.example))
    except ValueError as exc:
        return [f"{where}: `Example:` {exc}"]
    if len(found) != 1:
        return [
            f"{where}: `Example:` needs exactly one call, written as {form};"
            f" found {len(found)}"
        ]
    tool, arguments = found[0]
    if tool != action.tool:
        return [
            f"{where}: the example goes through `{tool}`; the action is tagged"
            f" for `{action.tool}`: write it as {form}"
        ]
    if not action.search and arguments.get("path") != action.path:
        return [
            f'{where}: the example\'s "path" is {json.dumps(arguments.get("path"))};'
            f" write it as {form}"
        ]
    if not action.search and next(iter(arguments)) != "path":
        return [
            f'{where}: the example has "path" after other keys; write it first: {form}'
        ]
    if action.search and "path" in arguments:
        return [f"{where}: a search takes no path: write the example as {form}"]
    try:
        if action.search:
            # this package's part of the search, whoever else takes part
            registry.bind_search(action, arguments)
        else:
            registry.resolve(tool, arguments)
    except DispatchError as exc:
        return [f"{where}: the example is not a call it accepts: {exc.message}"]
    return _search_kind(action, arguments.get(KIND_KEY)) if action.search else []


def _search_kind(action: Action, kind: object) -> list[str]:
    """The example must reach the search handler that supplied it."""
    where = location(action)
    if kind is not None and not isinstance(kind, str):
        return [
            f'{where}: the example searches with "{KIND_KEY}": {json.dumps(kind)};'
            f" `{KIND_KEY}` is one kind, written as text"
        ]
    if action.kinds and kind is not None:
        if not isinstance(kind, str) or kind.strip().lower() not in action.kinds:
            # at run time `t` chooses the package: this one would not be asked
            return [
                f'{where}: the example searches with "{KIND_KEY}": {json.dumps(kind)},'
                f" which this method does not find; its kinds are"
                f" {', '.join(action.kinds)}"
            ]
    return []


def argument_problems(action: Action) -> list[str]:
    where, doc = location(action), action.doc
    out: list[str] = []
    names = [p.name for p in action.params]
    if any(p.typed for p in action.params):
        return [
            f"{where}: describe the field `{p.name}` on the request model"
            for p in action.params
            if not p.text
        ]
    if names != list(doc.args):
        out.append(
            f"{where}: `Args:` has {', '.join(doc.args) or 'no entry'}; the"
            f" signature has {', '.join(names) or 'no argument'}. One entry per"
            " argument, in the signature's order, and none for the call context"
        )
    for p in action.params:
        if p.name in doc.args and not p.text:
            out.append(f"{where}: the argument `{p.name}` needs a description")
        elif p.name in doc.args and _needs_example(p) and "e.g." not in p.text:
            out.append(
                f"{where}: the argument `{p.name}` needs an example value in its"
                ' description, written as: e.g. "..."'
            )
    return out
