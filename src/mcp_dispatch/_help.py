"""Render compact help and the same pages at a terminal width."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import groupby
from typing import Protocol

from mcp_dispatch import calltext, tables
from mcp_dispatch._guide import Skill
from mcp_dispatch._reflection import (
    CALLS_KEY,
    KIND_KEY,
    MAX_CALLS,
    SEARCH_PATH,
    Action,
    PackageView,
    Param,
    sorted_by_name,
)
from mcp_dispatch._tags import SEARCH, Tool
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, DispatchError


class _Index(Protocol):
    tools: dict[str, Tool]
    availability: Callable[[], Mapping[str, str]] | None
    help_limit: int | None

    @property
    def write_batch(self) -> str: ...
    @property
    def host_tools(self) -> list[Tool]: ...
    @property
    def skills(self) -> dict[str, Skill]: ...
    def shown(self) -> Sequence[PackageView]: ...
    def action(self, package: str, name: str) -> Action: ...
    def package(self, name: str) -> PackageView: ...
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
            w = self.width
            self.lines.extend(
                wrapped
                for block in lines
                for line in block.split("\n")
                for wrapped in tables.wrap_line(line, w)
            )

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
    default = "required" if p.required else json.dumps(p.default)
    return (p.name, p.type_text(), default, p.text)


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
    """Example multi-kind search batch for help and hints."""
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


def _does(tool: Tool) -> str:
    """What a tool's actions do, in a word or three, from how it is marked."""
    if not tool.writes:
        return "reads"
    return "cannot be undone" if tool.destructive else "writes"


def _help_parts(path: str) -> list[str]:
    clean = path.strip()
    if not clean:
        return []
    if clean.startswith("/") or "//" in clean or clean == f"{SEARCH_PATH}/":
        raise DispatchError(BAD_INPUT, f"malformed help path {path!r}")
    return clean.removesuffix("/").split("/")


def _cap(text: str, limit: int | None) -> str:
    if limit is None or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…" if limit >= 1 else ""


def render(registry: _Index, path: str, width: int | None) -> str:
    page = Page(width)
    parts = _help_parts(path)
    if not parts:
        _help_root(registry, page)
    elif parts[0] == SEARCH_PATH and len(parts) <= 2:
        search(registry, page, parts[1] if len(parts) == 2 else None)
    elif len(parts) == 1:
        _help_package(registry, page, registry.package(parts[0]))
    else:
        action = registry.action(parts[0], parts[1])
        if len(parts) == 2:
            page.prose(f"{action.path} (tool: {action.tool}): {action.doc.summary}")
            registry._action_lines(page, action)
        elif len(parts) == 3:
            found = next((p for p in action.params if p.name == parts[2]), None)
            if found is None:
                msg = f"{action.path} has no argument {parts[2]!r}"
                raise DispatchError(NOT_FOUND, msg, hint=action.signature())
            parameter(page, f"{action.path}/{found.name}", found)
        else:
            msg = f"help goes as deep as <package>/<action>/<argument>?, not {path!r}"
            raise DispatchError(BAD_INPUT, msg)
    return _cap("\n".join(page.lines), registry.help_limit)


def _package_summary(pkg: PackageView, reasons: Mapping[str, str]) -> str:
    reason = reasons.get(pkg.name, "").strip()
    if not reason:
        return pkg.doc.summary
    return f"{pkg.doc.summary} (unavailable: {reason})".strip()


def _help_root(registry: _Index, page: Page) -> None:
    shown = registry.shown()
    reasons = registry.availability() if registry.availability is not None else {}
    page.prose("Packages installed here:" if shown else "No package is installed here.")
    if shown:
        rows = [(p.name, _package_summary(p, reasons)) for p in shown]
        page.table(
            ("package", "what it is"),
            rows,
            (f"- {name}: {summary}" for name, summary in rows),
        )
    if registry.searchers():
        page.gap()
        page.prose(
            f'Search: the `{SEARCH}` tool searches all of them, {SEARCH} {{"q":'
            f' "<words>"}}; the path "{SEARCH_PATH}?" shows its arguments.'
        )
    search_hint = f" `{SEARCH}` takes no path." if SEARCH in registry.tools else ""
    batch_policy = (
        "Each runs on its own and all are answered together."
        if registry.write_batch == "independent"
        else "Reads run on their own; writes are checked first and stop at the"
        " first failure while keeping earlier receipts."
    )
    page.prose(
        "",
        'A call is one tool and one JSON object: "path" is "<package>/<action>",'
        " every other key is an argument of that action.",
        "Tools: "
        + ", ".join(f"`{t.name}` ({_does(t)})" for t in registry.host_tools)
        + f". Each action goes through one of them.{search_hint}",
        f'Several calls at once: {{"{CALLS_KEY}": [{{...}}, {{...}}]}} holds up to'
        f" {MAX_CALLS} calls for one tool. {batch_policy}",
        'next: "<package>/?" lists a package\'s actions; "<package>/<action>?"'
        " shows its arguments. A path ending in ? runs nothing.",
    )


def _help_package(registry: _Index, page: Page, package: PackageView) -> None:
    page.prose(f"{package.name}: {package.doc.summary}")
    rows = [
        (a.path, a.tool, a.doc.summary)
        for tool in registry.host_tools
        for a in sorted_by_name(package.actions)
        if a.tool == tool.name
    ]

    def compact() -> Iterator[str]:
        for tool, actions in groupby(rows, key=lambda row: row[1]):
            yield f"through `{tool}`:"
            yield from (f"- {path}: {summary}" for path, _, summary in actions)

    if rows:
        page.gap()
        page.table(("action", "tool", "what it does"), rows, compact())
        page.gap()
    if package.search is not None and package.search in registry.searchers():
        kinds = ", ".join(package.search.kinds) or "any kind"
        page.prose(f"found through the `{SEARCH}` tool: {kinds}")
    own = [s.name for s in registry.skills.values() if s.package == package.name]
    if own:
        page.prose("skills: " + ", ".join(own))
    page.prose(f'next: "{package.name}/<action>?" shows an action\'s arguments')
