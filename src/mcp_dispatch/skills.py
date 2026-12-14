"""Skills: how-to guides a plugin ships beside its code, and the package that
reads them.

A skill is a markdown file in ``skills/`` beside the plugin's module. It says
which paths to call, in which order and why. It holds no parameter lists:
those come from the actions' signatures and docstrings (registry.py). Every
example call in a skill has one shape, the tool followed by its JSON, so they
can be found and checked against the signatures.

The file starts with a header, which is what the search matches::

    ---
    title: Share a hub
    summary: give another person access to a group of notes
    answers:
      - how do I let a colleague read my notes?
      - how do I stop sharing a hub?
    ---

``answers`` are the questions the skill answers, in the words of whoever
would ask. Other keys are allowed and ignored.

A host reads the headers from the files themselves when a package is
registered, and a skill's text only when it is asked for. Nothing is
generated from them: ``mcp-dispatch check`` reads the same files.
"""

from __future__ import annotations

import re
import threading as threading
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass as dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp_dispatch import calltext
from mcp_dispatch._guide import KIND as KIND
from mcp_dispatch._guide import UNASKED as UNASKED
from mcp_dispatch._guide import Skill as Skill
from mcp_dispatch._guide import _SkillSearch as _SkillSearch
from mcp_dispatch._guide import split as split
from mcp_dispatch._skill_meaning import UNASKED_SIMILARITY as UNASKED_SIMILARITY
from mcp_dispatch._skill_meaning import UNASKED_WITHIN as UNASKED_WITHIN
from mcp_dispatch._skill_meaning import UNASKED_WORDS as UNASKED_WORDS
from mcp_dispatch.calltext import _scan
from mcp_dispatch.errors import NOT_FOUND, DispatchError
from mcp_dispatch.index import MemoryIndex
from mcp_dispatch.index import words as words
from mcp_dispatch.tags import (
    SEARCH,
    Plugin,
    action,
    searches,
)

if TYPE_CHECKING:
    from mcp_dispatch._guide import Registry

#: the tools whose calls are looked for in a text unless a registry says
#: which it has (``Registry.example_calls``)
STANDARD_NAMES = calltext.STANDARD_NAMES
#: a skill's name, which is its file's: it is asked for in lower case
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
NAME_RULE = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md"
)


def read(
    package: str, file: Path, tools: Sequence[str]
) -> tuple[Skill | None, list[str]]:
    """One skill file: the skill, or what is wrong with the file."""
    where = f"{package}: skills/{file.name}"
    problems = []
    if not _NAME_RE.match(file.stem):
        problems.append(f"{where}: {NAME_RULE}; rename the file")
    try:
        header, body = split(file.read_text(encoding="utf-8"))
    except ValueError as exc:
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
    uses: list[str] = []
    try:
        for tool, arguments in example_calls(body, tools):
            path = SEARCH if tool == SEARCH else str(arguments["path"])
            if path not in uses:
                uses.append(path)
    except ValueError as exc:
        problems.append(f"{where}: {exc}")
    if problems:
        return None, problems
    assert isinstance(answers, list)
    return (
        Skill(
            file.stem,
            package,
            str(header["title"]),
            str(header["summary"]),
            tuple(answers),
            tuple(uses),
            file,
        ),
        [],
    )


def files(directory: Path) -> list[Path]:
    """The skill files of a directory, by the skills' names."""
    return sorted(directory.glob("*.md"), key=lambda file: file.stem)


def scan(
    package: str, directory: Path, tools: Sequence[str]
) -> tuple[list[Skill], list[str]]:
    """Every skill file of a directory, read from its header, and what is
    wrong with those that cannot be read."""
    skills, problems = [], []
    for file in files(directory):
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
    for found in _scan(text, tuple(tools), "example", False):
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


# ------------------------------------------------------------------ the search


def rank(skills: Iterable[Skill], q: str) -> list[Skill]:
    """The skills that match a task said in plain words, best first. A word in
    the name or title counts three, in the best matching answer two, in the
    summary one."""
    return _SkillSearch(MemoryIndex("words")).matches(skills, q)[0]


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


def _guide_answer(
    registry: Registry,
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
        lines.extend(
            [
                "No skill matches.",
                f"next: {list_all} lists them all",
            ]
        )
    if note:
        lines.append(note)
    return "\n".join(lines)


def _skill_text(registry: Registry, name: str, list_all: str) -> str:
    skill = registry.skills.get(name.strip().lower())
    if skill is None:
        raise DispatchError(
            NOT_FOUND,
            f"no skill is called {name!r}",
            hint=f"{list_all} lists them",
        )
    return skill.text


def skills_plugin(read: str) -> type[Plugin]:
    """The skill package of a host whose reading tool is called ``read``."""
    get_one = calltext.render(read, {"path": "skill/get", "name": "<name>"})
    read_one = f"next: {get_one} reads one"
    list_all = calltext.render(read, {"path": "skill/list"})

    class Skills(Plugin):
        """How-to guides: which calls to make for a task, in which order, and why."""

        @action(read)
        def list(self, call: Any) -> str:
            skills = self.registry.skills
            if not skills:
                return "No skills are installed here."
            return "\n".join([*(line(s) for s in skills.values()), read_one])

        list.__doc__ = _LIST_DOC.format(read=read)

        @action(read)
        def get(self, call: Any, *, name: str) -> str:
            return _skill_text(self.registry, name, list_all)

        get.__doc__ = _GET_DOC.format(read=read)

        @searches(kinds=[KIND])
        def search(
            self, call: Any, *, q: str, t: str | None = None, limit: int = 5
        ) -> str:
            """Find how-to guides for a task described in your own words.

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
            return _guide_answer(self.registry, q, t, limit)

    return Skills
