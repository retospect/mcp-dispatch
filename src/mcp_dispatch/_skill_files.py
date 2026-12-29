"""Read the files shipped by plugins and format the answers of the guide package."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any, Protocol

from mcp_dispatch import calltext
from mcp_dispatch._guide import (
    KIND,
    PATH,
    UNASKED,
    References,
    Skill,
    _SkillSearch,
    split,
)
from mcp_dispatch._resources import Root, guide_text
from mcp_dispatch._tags import SEARCH, action, searches
from mcp_dispatch.errors import NOT_FOUND, DispatchError

#: the tools whose calls are looked for in a text unless a registry says
#: which it has (``Registry.example_calls``)
STANDARD_NAMES = calltext.STANDARD_NAMES
#: a skill's name, which is its file's: it is asked for in lower case
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
NAME_RULE = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md"
)


def references(text: str, tools: Sequence[str]) -> tuple[tuple[str, ...], References]:
    """Collect example paths, prose references and qualified searches in one pass."""
    uses: list[str] = []
    kinds: list[str] = []
    guides: list[str] = []
    paths = PATH.findall(text)
    for tool, arguments in example_calls(text, tools):
        raw = arguments.get("path")
        path = (
            SEARCH
            if tool == SEARCH
            else (raw.strip() if isinstance(raw, str) else str(raw))
        )
        if path not in uses:
            uses.append(path)
        if tool == SEARCH and isinstance(kind := arguments.get("t"), str):
            kinds.append(kind.strip().lower())
        if path == "skill/get":
            guides.append(str(arguments.get("name", "")).strip().lower())
    return tuple(uses), References(tuple(paths), tuple(kinds), tuple(guides))


def read(
    package: str, file: Path, tools: Sequence[str]
) -> tuple[Skill | None, list[str]]:
    """One skill file: the skill, or what is wrong with the file."""
    where = f"{package}: skills/{file.name}"
    problems = []
    if not _NAME_RE.match(file.stem):
        problems.append(f"{where}: {NAME_RULE}; rename the file")
    try:
        header, body = split(guide_text(file))
    except (OSError, ValueError) as exc:
        return None, [*problems, f"{where}: {exc}"]
    for key in ("title", "summary"):
        if not isinstance(header.get(key), str) or not header[key]:
            problems.append(f"{where}: the header needs `{key}: <one line>`")
    answers = header.get("answers")
    if not isinstance(answers, list) or not answers or not all(answers):
        problems.append(
            f"{where}: the header needs `answers:` with one or more `- <question>`"
            " lines, the questions this skill answers"
        )
    try:
        uses, links = references(body, tools)
    except ValueError as exc:
        problems.append(f"{where}: {exc}")
    if problems:
        return None, problems
    assert isinstance(answers, list)
    skill = Skill(
        file.stem,
        package,
        str(header["title"]),
        str(header["summary"]),
        tuple(answers),
        uses,
        file,
    )
    object.__setattr__(skill, "_references", links)
    return skill, []


def files(directory: Path) -> list[Path]:
    """The skill files of a directory, by the skills' names."""
    return Root.at(directory).guides() if directory.is_dir() else []


def scan(
    package: str, directory: Path, tools: Sequence[str]
) -> tuple[list[Skill], list[str]]:
    """Every skill file of a directory, read from its header, and what is
    wrong with those that cannot be read."""
    skills, problems = [], []
    try:
        paths = files(directory)
    except OSError as exc:
        return [], [f"{package}: check the skills directory ({exc})"]
    for file in paths:
        skill, wrong = read(package, file, tools)
        problems += wrong
        if skill is not None:
            skills.append(skill)
    return skills, problems


# ------------------------------------------------------------- calls in a text


def example_calls(
    text: str, tools: Iterable[str] = STANDARD_NAMES
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every ``<tool> {...json...}`` in a text, as (tool, arguments).

    What follows a tool's name and an opening brace must be a JSON object: a
    call with its ``path`` (the search tool takes none), or ``calls``, a list
    of such objects, which gives one example per call. Anything else raises
    ``ValueError``, so a broken example fails the build and is not skipped.
    """
    for found in calltext.scan(text, tuple(tools), "example", False):
        tool, value = found.tool, found.arguments
        # several calls in one: each is an example of its own
        if "calls" in value and len(value) > 1:
            raise ValueError(
                f'"calls" stands alone in an example, each call inside it with'
                f" its own arguments: {value!r}"
            )
        calls = value.get("calls", [value])
        if (
            not isinstance(calls, list)
            or not calls
            or not all(isinstance(c, dict) for c in calls)
        ):
            raise ValueError(
                f'"calls" in an example is a list of one or more calls: {value!r}'
            )
        for one in calls:
            if tool != SEARCH and "path" not in one:
                raise ValueError(f"an example call has no path: {one!r}")
            yield tool, one


def line(skill: Skill) -> str:
    return f"- {skill.name} ({skill.package}): {skill.title}: {skill.summary}"


_LIST_DOC = """List every how-to guide installed here.

Returns:
    One line per guide: its name, the package it came with, its title and
    what it is for.

Example:
    {read} {{"path": "skill/list"}}
"""

_GET_DOC = """Read one how-to guide.

Args:
    name: The guide's name, as `skill/list` and the search show it,
        e.g. "share-a-hub".

Returns:
    The guide's text. Its example calls are checked against the actions.

Example:
    {read} {{"path": "skill/get", "name": "share-a-hub"}}
"""


_SEARCH_DOC = """Find how-to guides for a task described in your own words.

        Args:
            q: The task in plain words, e.g. "share a hub with a colleague".
            t: Ask for the guides alone, e.g. "skill". Left out, everything
                installed is searched, and up to three closely matching guides
                are shown alongside other results.
            limit: How many guides at most, e.g. 3.

        Returns:
            The best matches, one line each: name, package, title and what
            the guide is for.

        Example:
            search {"t": "skill", "q": "share a hub with a colleague"}
        """


class _GuideHost(Protocol):
    read_tool: str
    _skill_search: _SkillSearch
    _guide_allowed: Callable[[str], bool] | None

    @property
    def skills(self) -> dict[str, Skill]: ...

    def _skill_steps(self, skill: Skill) -> str: ...


class _Reader(Protocol):
    @property
    def registry(self) -> _GuideHost: ...


def _permitted(registry: _GuideHost, text: str) -> bool:
    return registry._guide_allowed is None or registry._guide_allowed(text)


def _guide_answer(
    registry: _GuideHost,
    q: str,
    t: str | None = None,
    limit: int = 5,
    *,
    beside: bool = False,
) -> str:
    if not registry.skills:
        return "No skills are installed here."
    read = registry.read_tool
    get_one = calltext.render(read, {"path": "skill/get", "name": "<name>"})
    list_all = calltext.render(read, {"path": "skill/list"})
    # where the guides alone answer, the search is one for guides, with or
    # without `t`
    found, note = registry._skill_search.matches(
        registry.skills.values(), q, beside=beside
    )
    lines = []
    if found and beside:
        lines.append(
            f"How-to guides that fit what you asked for (read one with {get_one}):"
        )
        lines.extend(line(s) for s in found[:UNASKED])
    elif found:
        lines.extend(line(s) for s in found[: max(1, limit)])
        lines.append(f"next: {get_one} reads one")
    elif not beside:
        lines.append("No skill matches.")
        if _permitted(registry, list_all):
            lines.append(f"next: {list_all} lists them all")
    if note:
        lines.append(note)
    return "\n".join(lines)


def _skill_text(registry: _GuideHost, name: str, list_all: str) -> str:
    skill = registry.skills.get(name.strip().lower())
    if skill is not None:
        body = skill.text
        if _permitted(registry, body):
            return body + registry._skill_steps(skill)
    raise DispatchError(
        NOT_FOUND,
        f"no skill is called {name!r}",
        hint=f"{list_all} lists them" if _permitted(registry, list_all) else None,
    )


def actions(
    read: str,
) -> tuple[Callable[..., str], Callable[..., str], Callable[..., str]]:
    """Bind the host's reading tool in the tags, examples and next steps."""
    get_one = calltext.render(read, {"path": "skill/get", "name": "<name>"})
    read_one = f"next: {get_one} reads one"
    list_all = calltext.render(read, {"path": "skill/list"})

    @action(read)
    def list(self: _Reader, call: Any) -> str:
        skills = self.registry.skills
        if not skills:
            return "No skills are installed here."
        return "\n".join([*(line(s) for s in skills.values()), read_one])

    list.__doc__ = _LIST_DOC.format(read=read)

    @action(read)
    def get(self: _Reader, call: Any, *, name: str) -> str:
        return _skill_text(self.registry, name, list_all)

    get.__doc__ = _GET_DOC.format(read=read)

    @searches(kinds=[KIND])
    def search(
        self: _Reader, call: Any, *, q: str, t: str | None = None, limit: int = 5
    ) -> str:
        return _guide_answer(self.registry, q, t, limit)

    search.__doc__ = _SEARCH_DOC
    return list, get, search


# Retain the public import path when callers serialize these functions.
read.__module__ = files.__module__ = scan.__module__ = "mcp_dispatch.skills"
example_calls.__module__ = line.__module__ = "mcp_dispatch.skills"
