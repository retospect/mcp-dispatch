"""Render compact help and the same pages at a terminal width."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from typing import Protocol

from mcp_dispatch import calltext, tables
from mcp_dispatch._reflection import CALLS_KEY, KIND_KEY, SEARCH_PATH, Action, Param
from mcp_dispatch.errors import NOT_FOUND, DispatchError
from mcp_dispatch.tags import SEARCH


class _Index(Protocol):
    def _action_lines(self, page: Page, action: Action) -> None: ...

    def searchers(self) -> list[Action]: ...


class Page:
    """Collect help in the compact form, or lay it out at a terminal width."""

    def __init__(self, width: int | None) -> None:
        self.width = width
        self.lines: list[str] = []

    def prose(self, *lines: str) -> None:
        if self.width is None:
            self.lines.extend(lines)
        else:
            for block in lines:
                for line in block.split("\n"):
                    self.lines.extend(tables.wrap_line(line, self.width))

    def gap(self) -> None:
        if self.width is not None and self.lines and self.lines[-1]:
            self.lines.append("")

    def table(
        self,
        headings: tuple[str, ...],
        rows: Sequence[tuple[str, ...]],
        compact: Iterable[str],
    ) -> None:
        if self.width is None:
            self.lines.extend(compact)
        else:
            self.lines.extend(tables.render(headings, rows, self.width))


def _param_row(p: Param) -> tuple[str, str, str, str]:
    return (
        p.name,
        p.type_text(),
        "required" if p.required else json.dumps(p.default),
        p.text,
    )


def _param_text(row: tuple[str, str, str, str]) -> str:
    _, kind, default, description = row
    need = default if default == "required" else f"default {default}"
    return f"({kind}; {need}): {description}".rstrip()


def parameter(page: Page, heading: str, param: Param) -> None:
    row = _param_row(param)
    if page.width is None:
        page.prose(f"{heading} {_param_text(row)}")
    else:
        _, kind, default, description = row
        page.prose(heading, f"Type: {kind}", f"Default: {default}")
        if description:
            page.prose(f"Description: {description}")


def search(registry: _Index, page: Page, param: str | None) -> None:
    searchers = registry.searchers()
    if not searchers:
        raise DispatchError(NOT_FOUND, "nothing installed here can be searched")
    kinds = [
        (a.kinds or ("any other",), a.package)
        for a in sorted(searchers, key=lambda a: (not a.kinds, a.package))
    ]
    kinds_line = "Kinds: " + "; ".join(
        f"{', '.join(names)} ({package})" for names, package in kinds
    )
    if param is not None:
        _search_param(page, param, kinds_line, searchers)
        return
    page.prose(
        f"{SEARCH_PATH} (a tool of its own, it takes no path): one search over"
        f" everything installed. `{KIND_KEY}` names one kind and the package that"
        f" finds it answers; without `{KIND_KEY}` every package answers whose"
        " search takes the arguments given.",
    )
    page.gap()
    page.table(
        ("kind", "package"),
        [(name, package) for names, package in kinds for name in names],
        [kinds_line],
    )
    page.gap()
    page.lines.append(
        "For several kinds send several calls: " + several_kinds(searchers)
    )
    for action in searchers:
        page.gap()
        page.prose(f"[{action.package}] {action.doc.summary}")
        registry._action_lines(page, action)


def several_kinds(searchers: list[Action]) -> str:
    """Two kinds in one call, as it is sent: with kinds that are found
    here where a package names some, with blanks where none does."""
    kinds = [kind for a in searchers for kind in a.kinds][:2]
    kinds += ["<kind>", "<another kind>"][len(kinds) :]
    calls = [{"q": "<words>", KIND_KEY: kind} for kind in kinds]
    return calltext.render(SEARCH, {CALLS_KEY: calls})


def action_lines(
    page: Page, action: Action, used_by: Callable[[str], list[str]]
) -> None:
    if action.doc.body:
        page.gap()
        page.prose(action.doc.body)
    if action.kinds and not action.search:
        page.prose("Works on: " + ", ".join(action.kinds))
    page.gap()
    if action.params:
        rows = [_param_row(p) for p in action.params]

        def compact() -> Iterator[str]:
            yield "Arguments:"
            yield from (f"- {row[0]} {_param_text(row)}" for row in rows)

        page.table(("argument", "type", "default", "what it is"), rows, compact())
    else:
        page.prose("Arguments: none")
    used = used_by(action.path) if not action.search else []
    if action.doc.returns or action.doc.example or used:
        page.gap()
    if action.doc.returns:
        page.prose(f"Returns: {action.doc.returns}")
    if action.doc.example:
        page.lines.append(f"Example: {action.doc.example}")
    if used:
        page.prose("Skills that use it: " + ", ".join(used))


def _search_param(
    page: Page, param: str, kinds_line: str, searchers: list[Action]
) -> None:
    if param == KIND_KEY:
        page.prose(kinds_line)
    for a in searchers:
        for p in a.params:
            if p.name == param:
                page.gap()
                parameter(page, f"{SEARCH_PATH}/{p.name} for {a.package}", p)
    if not page.lines:
        raise DispatchError(
            NOT_FOUND,
            f"{SEARCH_PATH} has no argument {param!r}",
            hint="; ".join(a.signature() for a in searchers),
        )
