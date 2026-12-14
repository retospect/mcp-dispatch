"""Read guide headers and match them against tasks using the host's index."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mcp_dispatch._skill_meaning import (
    UNASKED_SIMILARITY,
    UNASKED_WITHIN,
    UNASKED_WORDS,
)
from mcp_dispatch.index import MemoryIndex, words

_KEY_RE = re.compile(r"^([A-Za-z][\w-]*):(.*)$")


@dataclass(frozen=True)
class Skill:
    """A guide with its searchable header and the path to its full text."""

    # Keep the original module path for serialization.
    __module__ = "mcp_dispatch.skills"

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


#: the kind a search names to ask for the guides alone
KIND = "skill"
#: how many guides a search for something else names at most
UNASKED = 3

_FALLBACK = "Guide search used shared words because the meaning model was unavailable."


class _SkillSearch:
    """The guides as a kind of the store in memory (index.py), and the bars a
    guide has to clear to be named. A guide is a thing of its package, of the
    kind ``skill``, with its file's name as ref; its pieces are its title, its
    summary and each of its ``answers``."""

    def __init__(self, index: MemoryIndex) -> None:
        self.index = index
        self.words_only = index.by == "words"
        #: the guides as they were put into the store, by package and name
        self._put: dict[tuple[str, str], Skill] = {}
        self._lock = threading.Lock()

    def keep(self, guides: Iterable[Skill]) -> dict[tuple[str, str], Skill]:
        """Bring the store in step with the guides installed now. The
        registry holds them, in a dict that a host or a test may add to: so
        this is done when a package is registered and before each search for
        guides, and the store is no second list to maintain."""
        now = {(s.package, s.name): s for s in guides}
        with self._lock:
            for key in [k for k, s in self._put.items() if now.get(k) != s]:
                self.index.remove(key[0], KIND, key[1])
                del self._put[key]
            for key, skill in now.items():
                if key in self._put:
                    continue
                texts = (skill.title, skill.summary, *skill.answers)
                for piece, text in enumerate(texts):
                    self.index.put(skill.package, KIND, skill.name, text, piece)
                self._put[key] = skill
        return now

    def matches(
        self, skills: Iterable[Skill], q: str, *, beside: bool = False
    ) -> tuple[list[Skill], str]:
        """The guides for ``q``, best first, and a line to add when the model
        could not be used. ``beside``: the search named no kind and other
        packages answer too, so a guide is named only when it fits well."""
        guides = tuple(skills)
        if not guides or not q.strip():
            return [], ""
        asked = words(q)
        if beside and not self.words_only and len(asked) < UNASKED_WORDS:
            # a word alone is close to every guide that has it: say
            # nothing, and do not load the model for it
            return [], ""
        put = self.keep(guides)
        hits = self.index.search(q, kind=KIND, limit=None)
        found = [
            (put[h.package, h.ref], h.score) for h in hits if (h.package, h.ref) in put
        ]
        if hits.by == "meaning":
            if beside and found:
                bar = max(UNASKED_SIMILARITY, found[0][1] - UNASKED_WITHIN)
                found = [pair for pair in found if pair[1] > bar][:UNASKED]
            return [skill for skill, _ in found], ""
        if beside:
            # one shared word is too little: a search for notes about a hub
            # would bring every guide that has "hub" in its name
            found = [
                (s, score)
                for s, score in found
                if len(
                    asked & words(" ".join((s.name, s.title, s.summary, *s.answers)))
                )
                >= 2
            ]
        return [skill for skill, _ in found], "" if self.words_only else _FALLBACK


class Registry(Protocol):
    """What plugins use to find guides on their host."""

    index: MemoryIndex
    read_tool: str
    _skill_search: _SkillSearch

    @property
    def skills(self) -> dict[str, Skill]: ...

    def best_skills(self, q: str, limit: int = 2) -> list[Skill]: ...


# Preserve the original import path for callers that serialize these functions.
split.__module__ = "mcp_dispatch.skills"
