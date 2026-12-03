"""The index: one search over things of any kind, and its store in memory.

A thing is ``(package, kind, ref)``. It has pieces, several texts for one
thing, each matched on its own: the score of a thing is that of its closest
piece. The interface is three calls, ``put``, ``remove`` and ``search``, and
there are to be two stores behind it (docs/services.md, part 5): this one,
and one in Postgres, a package of its own, which is not built.

The store in memory is for what a package ships in its wheel and everyone
may read; the how-to guides are its first kind (skills.py). It has no "who
may read", so nothing a person wrote belongs in it. It belongs to one
process and is built again in each: a piece is embedded at the first search
that needs it, and nothing is written beside it.

There is no stub here to say what a thing is called (part 4), so its pieces
say it: piece 0 is its title and piece 1, where there is one, the line a hit
shows. The rest are its other texts.

A plugin is to reach a store through a handle that binds its package and
takes the call (part 1, not built). Until then the store is the registry's,
``Registry.index``, and takes the package by name and no call.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import sumprod
from typing import Literal

from mcp_dispatch import _skill_meaning as meaning

_WORD_RE = re.compile(r"[a-z0-9]+")
# words that say nothing about which thing is meant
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

type Key = tuple[str, str, str]  # package, kind, ref


def words(text: str) -> set[str]:
    """The words of a text that say something, in lower case."""
    return set(_WORD_RE.findall(text.lower())) - _STOP


@dataclass(frozen=True)
class Hit:
    package: str
    kind: str
    ref: str
    piece: int  # the piece that matched best
    #: by meaning how close that piece is, 0 to 1; by words what the shared
    #: words count (:meth:`MemoryIndex.search`)
    score: float
    title: str
    line: str


class Hits(list[Hit]):
    """The hits of one search, best first. ``by`` says how they were found:
    by "meaning", or by "words" where the store is set up for words or its
    model cannot be used now."""

    def __init__(
        self, hits: Iterable[Hit] = (), by: Literal["meaning", "words"] = "meaning"
    ) -> None:
        super().__init__(hits)
        self.by = by


@dataclass
class _Thing:
    texts: dict[int, str] = field(default_factory=dict)
    #: of the pieces that were embedded; a piece whose text changes loses its own
    vectors: dict[int, list[float]] = field(default_factory=dict)

    @property
    def title(self) -> str:
        return self.texts.get(0, "")

    @property
    def line(self) -> str:
        return self.texts.get(1, "")


class MemoryIndex:
    """The store in memory. ``by`` is how it matches: by "meaning", with the
    model of ``_skill_meaning.py``, which is loaded at the first search that
    needs it, or by "words", which loads nothing."""

    def __init__(self, by: Literal["meaning", "words"] = "meaning") -> None:
        if by not in ("meaning", "words"):
            raise ValueError(f'by must be "meaning" or "words", got {by!r}')
        self.by = by
        self._things: dict[Key, _Thing] = {}
        # calls come in on several threads. A search holds it while the model
        # works, so a piece is embedded once
        self._lock = threading.RLock()

    def put(self, package: str, kind: str, ref: str, text: str, piece: int = 0) -> None:
        """Index one text of a thing. A later text for the same piece
        replaces the earlier one."""
        with self._lock:
            thing = self._things.setdefault((package, kind, ref), _Thing())
            if thing.texts.get(piece) != text:
                thing.texts[piece] = text
                thing.vectors.pop(piece, None)

    def remove(self, package: str, kind: str, ref: str) -> None:
        """Take a thing out, with all its pieces."""
        with self._lock:
            self._things.pop((package, kind, ref), None)

    def search(
        self,
        q: str,
        package: str | None = None,
        kind: str | None = None,
        limit: int | None = 10,
    ) -> Hits:
        """The things that match ``q``, best first, of one package or one
        kind where that is named; ``limit`` None for all of them.

        By meaning a thing matches when its closest piece is closer than the
        bar below which a match is noise (``ASKED_SIMILARITY``, measured on
        guides). By words it matches when it shares a word that says
        something: a word in its ref or title counts three, in its line one,
        in the best matching of its other pieces two. Things that match alike
        come by their words, then by their refs.
        """
        with self._lock:
            things = self._chosen(package, kind)
            if not things or not q.strip():
                return Hits(by=self.by)
            asked = words(q)
            counted = {key: _word_score(asked, key[2], t) for key, t in things.items()}
            close = None if self.by == "words" else self._closest(q, things)
            if close is None:
                found = {
                    key: (_best_by_words(asked, things[key]), float(count))
                    for key, count in counted.items()
                    if count
                }
            else:
                found = {
                    key: pair
                    for key, pair in close.items()
                    if pair[1] > meaning.ASKED_SIMILARITY
                }
            ranked = sorted(
                found, key=lambda k: (-found[k][1], -counted[k], k[2], k[0], k[1])
            )
            return Hits(
                (
                    Hit(*key, *found[key], things[key].title, things[key].line)
                    for key in ranked[:limit]
                ),
                by="words" if close is None else "meaning",
            )

    def closest(
        self, q: str, package: str | None = None, kind: str | None = None
    ) -> dict[Key, tuple[int, float]] | None:
        """Every thing with its closest piece and how close that is to ``q``,
        with no bar applied: what a bar is measured with. None while the
        model cannot be used."""
        with self._lock:
            things = self._chosen(package, kind)
            return self._closest(q, things) if things else {}

    def _chosen(self, package: str | None, kind: str | None) -> dict[Key, _Thing]:
        return {
            key: thing
            for key, thing in self._things.items()
            if package in (None, key[0]) and kind in (None, key[1])
        }

    def _closest(
        self, q: str, things: dict[Key, _Thing]
    ) -> dict[Key, tuple[int, float]] | None:
        pending = [
            (thing, piece)
            for thing in things.values()
            for piece in sorted(thing.texts)
            if piece not in thing.vectors
        ]
        embedded = meaning.embedded([t.texts[piece] for t, piece in pending], q)
        if embedded is None:
            return None
        vectors, query = embedded
        for (thing, piece), vector in zip(pending, vectors, strict=True):
            thing.vectors[piece] = vector
        return {
            key: max(
                (
                    (piece, sumprod(query, thing.vectors[piece]))
                    for piece in sorted(thing.vectors)
                ),
                key=lambda pair: pair[1],
            )
            for key, thing in things.items()
        }


def _word_score(asked: set[str], ref: str, thing: _Thing) -> int:
    rest = (text for piece, text in thing.texts.items() if piece > 1)
    return (
        3 * len(asked & words(f"{ref} {thing.title}"))
        + 2 * max((len(asked & words(text)) for text in rest), default=0)
        + len(asked & words(thing.line))
    )


def _best_by_words(asked: set[str], thing: _Thing) -> int:
    return max(sorted(thing.texts), key=lambda p: len(asked & words(thing.texts[p])))
