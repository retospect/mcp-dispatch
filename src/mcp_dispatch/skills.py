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

A running host reads ``skills/index.json``, which is generated from the
headers (``mcp-dispatch update``) and compared with them in CI
(``mcp-dispatch check``), and reads a skill's text only when it is asked for.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from mcp_dispatch._skill_meaning import (
    ASKED_SIMILARITY,
    UNASKED_SIMILARITY,
    UNASKED_WITHIN,
    UNASKED_WORDS,
    SkillVectors,
)
from mcp_dispatch.errors import NOT_FOUND, DispatchError
from mcp_dispatch.tags import (
    CREATE,
    DESTROY,
    GET,
    SEARCH,
    SHARE,
    Plugin,
    action,
    searches,
)

if TYPE_CHECKING:
    from mcp_dispatch.registry import Registry


#: the tools whose calls are looked for in a text unless a registry says
#: which it has (``Registry.example_calls``)
STANDARD_NAMES = (GET, CREATE, DESTROY, SHARE, SEARCH)
INDEX = "index.json"
UPDATE = "run `mcp-dispatch update`"
_WORD_RE = re.compile(r"[a-z0-9]+")
_KEY_RE = re.compile(r"^([A-Za-z][\w-]*):(.*)$")
#: a skill's name, which is its file's: it is asked for in lower case
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
NAME_RULE = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md"
)
# words that say nothing about which skill is meant
_STOP = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "how",
        "i",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "the",
        "this",
        "to",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "you",
        "your",
    }
)


@dataclass(frozen=True)
class Skill:
    name: str  # the file's name without .md
    package: str
    title: str
    summary: str
    answers: tuple[str, ...]
    #: the paths its example calls name ("search" for a search)
    uses: tuple[str, ...]
    file: Path

    @property
    def text(self) -> str:
        """The guide itself, without its header; read when asked for."""
        return split(self.file.read_text(encoding="utf-8"))[1]

    def entry(self) -> dict[str, Any]:
        """Its entry in the index."""
        return {
            "title": self.title,
            "summary": self.summary,
            "answers": list(self.answers),
            "uses": list(self.uses),
        }


# ------------------------------------------------------------------ the header


def _plain(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def split(text: str) -> tuple[dict[str, str | list[str]], str]:
    """A skill file as (header, body).

    The header is the small part of YAML that skill files use: ``key: value``,
    ``key: [a, b]``, and ``key:`` followed by ``- item`` lines. Anything else
    raises ``ValueError`` naming the line.
    """
    # a byte order mark or an empty line before the header is no part of it
    lines = text.lstrip("\ufeff").lstrip().splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("the file does not start with a header (a line `---`)")
    try:
        end = next(n for n in range(1, len(lines)) if lines[n].strip() == "---")
    except StopIteration:
        raise ValueError("the header is not closed (a second line `---`)") from None
    header: dict[str, str | list[str]] = {}
    key: str | None = None
    for number, line in enumerate(lines[1:end], 2):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        found = _KEY_RE.match(line)
        if found:
            key, value = found.group(1), found.group(2).strip()
            if value.startswith("[") and value.endswith("]"):
                header[key] = [_plain(v) for v in value[1:-1].split(",") if v.strip()]
            else:
                header[key] = _plain(value) if value else []
        elif line.lstrip().startswith("- ") and key is not None:
            items = header[key]
            if not isinstance(items, list):
                raise ValueError(f"line {number}: `{key}` has a value and a list")
            items.append(_plain(line.lstrip()[2:]))
        else:
            raise ValueError(f"line {number} of the header is not understood: {line!r}")
    return header, "\n".join(lines[end + 1 :]).strip()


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


# ------------------------------------------------------------------- the index


def index_text(skills: Iterable[Skill]) -> str:
    """The index of a directory's skills, as the text of ``index.json``."""
    entries = {s.name: s.entry() for s in sorted(skills, key=lambda s: s.name)}
    return json.dumps({"skills": entries}, indent=1, ensure_ascii=False) + "\n"


def load_index(package: str, directory: Path) -> list[Skill]:
    """The skills of a directory as its index lists them; no skill file is
    read. An index that is missing, unreadable or lists other files than
    there are raises ``ValueError`` and says what to run."""
    index = directory / INDEX
    names = [f.stem for f in files(directory)]
    where = f"package {package!r}: {index}"
    if not index.is_file():
        if not names:
            return []
        raise ValueError(f"{where} is missing; {UPDATE}")
    try:
        entries = json.loads(index.read_text(encoding="utf-8"))["skills"]
        skills = [
            Skill(
                name,
                package,
                entry["title"],
                entry["summary"],
                tuple(entry["answers"]),
                tuple(entry["uses"]),
                directory / f"{name}.md",
            )
            for name, entry in entries.items()
        ]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"{where} cannot be read ({exc!r}); {UPDATE}") from exc
    unreadable = [name for name in entries if not _NAME_RE.match(name)]
    if unreadable:
        # an index written by hand: the updater refuses such a name
        raise ValueError(
            f"{where} lists {', '.join(unreadable)}: {NAME_RULE}; rename the"
            f" file and {UPDATE}"
        )
    if sorted(entries) != names:
        missing = sorted(set(names) - set(entries))
        gone = sorted(set(entries) - set(names))
        said = [
            f"{word}: {', '.join(found)}"
            for word, found in (("not in it", missing), ("no such file", gone))
            if found
        ]
        raise ValueError(f"{where} is out of date ({'; '.join(said)}); {UPDATE}")
    return skills


# ------------------------------------------------------------- calls in a text


@lru_cache(maxsize=32)
def _call_re(tools: tuple[str, ...]) -> re.Pattern[str]:
    return re.compile(rf"\b({'|'.join(map(re.escape, tools))}) (?=\{{)")


def _shown(text: str, start: int) -> str:
    """An example as a message shows it: from the tool's name to the end of
    its line."""
    end = text.find("\n", start)
    shown = text[start : end if end != -1 else None].strip()
    return shown[:200] + "..." if len(shown) > 200 else shown


def _not_json(text: str, start: int, exc: json.JSONDecodeError) -> str:
    """What is wrong with an example that cannot be read: the example, the
    place, and for the slips that are made most, what to write."""
    head = f"the example `{_shown(text, start)}` is not JSON: "
    rest = text[exc.pos : exc.pos + 24]
    spot = rest.split("\n")[0].strip()
    if rest[:1] in ("\n", "\r"):  # the decoder stopped at a line break in a string
        return (
            head + "a string goes on past the end of its line. Close it with"
            ' `"`; a line break inside a string is written \\n'
        )
    before, after = text[: exc.pos].rstrip(), text[exc.pos :].lstrip()
    if (after[:1] == "," and after[1:].lstrip()[:1] in ("}", "]")) or (
        after[:1] in ("}", "]") and before.endswith(",")
    ):
        # said in the library's words: the decoder's differ between Pythons
        return head + "a comma stands before a closing bracket; take it out"
    place = f"at `{spot}`" if spot else "where the text ends"
    said = f"{head}{exc.msg.removesuffix(' at')} {place}"
    if spot.startswith("<"):
        said += (
            ". An example is the call as it is sent. A blank to fill is a"
            ' string, quotes included: "<the id>". A number or true/false has'
            " no blank: write a real value, e.g. 5"
        )
    return said


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON value; write a number")


def example_calls(
    text: str, tools: Iterable[str] = STANDARD_NAMES
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every ``<tool> {...json...}`` in a text, as (tool, arguments).

    What follows a tool's name and an opening brace must be a JSON object: a
    call with its ``path`` (the search tool takes none), or ``calls``, a list
    of such objects, which gives one example per call. Anything else raises
    ``ValueError``, so a broken example fails the build and is not skipped.
    """
    decoder = json.JSONDecoder(parse_constant=_no_constant)
    for found in _call_re(tuple(tools)).finditer(text):
        tool = found.group(1)
        try:
            value, _ = decoder.raw_decode(text, found.end())
        except json.JSONDecodeError as exc:
            raise ValueError(_not_json(text, found.start(), exc)) from exc
        except ValueError as exc:  # NaN, Infinity
            raise ValueError(
                f"the example `{_shown(text, found.start())}` is not JSON: {exc}"
            ) from exc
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


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower())) - _STOP


def _word_score(skill: Skill, asked: set[str]) -> int:
    return (
        3 * len(asked & _words(f"{skill.name} {skill.title}"))
        + 2 * max((len(asked & _words(a)) for a in skill.answers), default=0)
        + len(asked & _words(skill.summary))
    )


def rank(skills: Iterable[Skill], q: str) -> list[Skill]:
    """The skills that match a task said in plain words, best first. A word in
    the name or title counts three, in the best matching answer two, in the
    summary one."""
    asked = _words(q)
    scored = []
    for skill in skills:
        score = _word_score(skill, asked)
        if score:
            scored.append((score, skill))
    scored.sort(key=lambda pair: (-pair[0], pair[1].name))
    return [skill for _, skill in scored]


#: the kind a search names to ask for the guides alone
KIND = "skill"
#: how many guides a search for something else names at most
UNASKED = 3


def fits(skills: Iterable[Skill], q: str) -> list[Skill]:
    """The skills that fit a task well enough to be named in a search that
    did not ask for skills: those that share two words with it, best first.
    One shared word is too little: a search for notes about a hub would
    bring every guide that has "hub" in its name."""
    asked = _words(q)
    return [
        skill
        for skill in rank(skills, q)
        if len(
            asked
            & _words(" ".join((skill.name, skill.title, skill.summary, *skill.answers)))
        )
        >= 2
    ]


_FALLBACK = "Guide search used shared words because the meaning model was unavailable."


class _SkillSearch:
    def __init__(self, mode: Literal["meaning", "words"]) -> None:
        if mode not in ("meaning", "words"):
            raise ValueError(f'skill_search must be "meaning" or "words", got {mode!r}')
        self.words_only = mode == "words"
        self._vectors = SkillVectors()

    def matches(
        self, skills: Iterable[Skill], q: str, *, beside: bool = False
    ) -> tuple[list[Skill], str]:
        """The guides for ``q``, best first, and a line to add when the model
        could not be used. ``beside``: the search named no kind and other
        packages answer too, so a guide is named only when it fits well."""
        guides = tuple(skills)
        if not guides or not q.strip():
            return [], ""
        if not self.words_only:
            words = _words(q)
            if beside and len(words) < UNASKED_WORDS:
                # a word alone is close to every guide that has it: say
                # nothing, and do not load the model for it
                return [], ""
            bar = UNASKED_SIMILARITY if beside else ASKED_SIMILARITY
            scores = self._vectors.scores(guides, q)
            if scores is not None:
                if beside:
                    bar = max(bar, max(scores) - UNASKED_WITHIN)
                ranked = sorted(
                    (
                        (s, score)
                        for s, score in zip(guides, scores, strict=True)
                        if score > bar
                    ),
                    key=lambda pair: (
                        -pair[1],
                        -_word_score(pair[0], words),
                        pair[0].name,
                    ),
                )
                if beside:
                    ranked = ranked[:UNASKED]
                return [s for s, _ in ranked], ""
        found = fits(guides, q) if beside else rank(guides, q)
        return found, "" if self.words_only else _FALLBACK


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
    # where the guides alone answer, the search is one for guides, with or
    # without `t`
    found, note = registry._skill_search.matches(
        registry.skills.values(), q, beside=beside
    )
    lines = []
    if found and beside:
        lines.append(
            "How-to guides that fit what you asked for (read one with"
            f' {read} {{"path": "skill/get", "name": "<name>"}}):'
        )
        lines.extend(line(s) for s in found[:UNASKED])
    elif found:
        lines.extend(line(s) for s in found[: max(1, limit)])
        lines.append(
            f'next: {read} {{"path": "skill/get", "name": "<name>"}} reads one'
        )
    elif not beside:
        lines.extend(
            [
                "No skill matches.",
                f'next: {read} {{"path": "skill/list"}} lists them all',
            ]
        )
    if note:
        lines.append(note)
    return "\n".join(lines)


def skills_plugin(read: str) -> type[Plugin]:
    """The skill package of a host whose reading tool is called ``read``."""
    read_one = f'next: {read} {{"path": "skill/get", "name": "<name>"}} reads one'
    list_all = f'{read} {{"path": "skill/list"}}'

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
            skill = self.registry.skills.get(name.strip().lower())
            if skill is None:
                raise DispatchError(
                    NOT_FOUND,
                    f"no skill is called {name!r}",
                    hint=f"{list_all} lists them",
                )
            return skill.text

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
