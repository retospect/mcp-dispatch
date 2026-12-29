"""In-memory semantic and word search index for package guides and items."""

from __future__ import annotations

import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from math import sumprod
from typing import Literal

from mcp_dispatch import _skill_meaning as meaning
from mcp_dispatch._skill_meaning import (
    UNASKED_SIMILARITY as UNASKED_SIMILARITY,
)
from mcp_dispatch._skill_meaning import UNASKED_WITHIN as UNASKED_WITHIN
from mcp_dispatch._skill_meaning import UNASKED_WORDS as UNASKED_WORDS
from mcp_dispatch._skill_meaning import Embedder as Embedder
from mcp_dispatch._skill_meaning import available as meaning_available
from mcp_dispatch._skill_meaning import configure_meaning as configure_meaning
from mcp_dispatch._skill_meaning import reset_meaning as reset_meaning

__all__ = [
    "UNASKED_SIMILARITY",
    "UNASKED_WITHIN",
    "UNASKED_WORDS",
    "Embedder",
    "Hit",
    "Hits",
    "Key",
    "MemoryIndex",
    "configure_meaning",
    "meaning_available",
    "reset_meaning",
    "words",
]

_WORD_RE = re.compile(r"[a-z0-9]+")
# words that say nothing about which thing is meant
_STOP = frozenset(
    _WORD_RE.findall(
        "a an and are as at be by can do does for from how i in is it my of on or"
        " the this to what when where which who why with you your"
    )
)

type Key = tuple[str, str, str]  # package, kind, ref


def words(text: str) -> set[str]:
    """The words of a text that say something, in lower case."""
    return set(_WORD_RE.findall(text.lower())) - _STOP


@dataclass(frozen=True)
class Hit:
    """One ranked search match returned by :meth:`MemoryIndex.search`."""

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
    """Ranked search hits tagged with ``by`` ("meaning" or "words")."""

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
    """In-memory index matching by "meaning" (lazy model) or "words"."""

    def __init__(self, by: Literal["meaning", "words"] = "meaning") -> None:
        if by not in ("meaning", "words"):
            raise ValueError(f'by must be "meaning" or "words", got {by!r}')
        self.by = by
        self._things: dict[Key, _Thing] = {}
        self._generation: tuple[int, int] | None = None
        # calls come in on several threads. A search holds it while the model
        # works, so a piece is embedded once
        self._lock = threading.RLock()

    def put(self, package: str, kind: str, ref: str, text: str, piece: int = 0) -> None:
        """Index one text piece of a thing, replacing any earlier text."""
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
        """Return matching items best-first by meaning (or word fallback)."""
        with self._lock:
            things = self._chosen(package, kind)
            if not things or not q.strip():
                return Hits(by=self.by)
            asked = words(q)
            counted = {k: _word_score(asked, k[2], t) for k, t in things.items()}
            close = None if self.by == "words" else self._closest(q, things)
            if close is None:
                found = {
                    k: (_best_by_words(asked, things[k]), float(c))
                    for k, c in counted.items()
                    if c
                }
            else:
                found = {
                    k: p for k, p in close.items() if p[1] > meaning.ASKED_SIMILARITY
                }
            ranked = sorted(
                found, key=lambda k: (-found[k][1], -counted[k], k[2], k[0], k[1])
            )
            hits = (
                Hit(*k, *found[k], things[k].title, things[k].line)
                for k in ranked[:limit]
            )
            return Hits(hits, by="words" if close is None else "meaning")

    def closest(
        self, q: str, package: str | None = None, kind: str | None = None
    ) -> dict[Key, tuple[int, float]] | None:
        """Every thing with its closest piece and similarity to ``q``, or None."""
        with self._lock:
            things = self._chosen(package, kind)
            return self._closest(q, things) if things else {}

    def _chosen(self, package: str | None, kind: str | None) -> dict[Key, _Thing]:
        return {
            k: t
            for k, t in self._things.items()
            if package in (None, k[0]) and kind in (None, k[1])
        }

    def _closest(
        self, q: str, things: dict[Key, _Thing]
    ) -> dict[Key, tuple[int, float]] | None:
        for _ in range(3):
            cur = meaning.generation()
            if self._generation != cur:
                for thing in self._things.values():
                    thing.vectors.clear()
                self._generation = cur
            pending = [
                (t, p)
                for t in things.values()
                for p in sorted(t.texts)
                if p not in t.vectors
            ]
            snap = meaning.embedded_snapshot([t.texts[p] for t, p in pending], q)
            if snap is None:
                return None
            vectors, query, gen = snap
            if gen != cur:
                for thing in self._things.values():
                    thing.vectors.clear()
                self._generation = None
                continue
            for (thing, piece), vector in zip(pending, vectors, strict=True):
                thing.vectors[piece] = vector
            return {
                k: max(
                    ((p, sumprod(query, t.vectors[p])) for p in sorted(t.vectors)),
                    key=lambda x: x[1],
                )
                for k, t in things.items()
            }
        return None


def _word_score(asked: set[str], ref: str, thing: _Thing) -> int:
    rest = (text for piece, text in thing.texts.items() if piece > 1)
    best = max((len(asked & words(text)) for text in rest), default=0)
    return (
        3 * len(asked & words(f"{ref} {thing.title}"))
        + 2 * best
        + len(asked & words(thing.line))
    )


def _best_by_words(asked: set[str], thing: _Thing) -> int:
    return max(sorted(thing.texts), key=lambda p: len(asked & words(thing.texts[p])))
