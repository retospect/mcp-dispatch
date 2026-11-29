"""The process owns the model. Each registry owns its skill vectors."""

from __future__ import annotations

import os
from collections.abc import Callable
from itertools import islice
from math import sumprod
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from mcp_dispatch.skills import Skill

_MODEL = "BAAI/bge-base-en-v1.5"
_QUERY = "Represent this sentence for searching relevant passages: "
# Measured on tests/data (13 guides, 156 paraphrases that share at most one
# word with their guide, 40 unrelated searches), with the instruction:
# the right guide is first for 148 and scores .414 to .850, median .633.
#
# A search for guides: a guide answers above ASKED_SIMILARITY. At .47 the
# right guide answers 154 of 156 paraphrases; of the 31 unrelated searches
# of two words or more, 6 are answered (.552 at most), 25 get "no match".
ASKED_SIMILARITY = 0.47
# A search that names no kind, beside other packages: a guide is named above
# UNASKED_SIMILARITY, within UNASKED_WITHIN of the best guide, and only
# when the search has UNASKED_WORDS words that are not stop words.
# One-word searches are what score high against any guide ("hub" .764,
# "person" .732) and had forced a bar of .77, where 4 of 156 paraphrases
# named their guide. With two words the highest unrelated search scores
# .552, and a search for notes that says "notes" comes to .594 against the
# guides on notes. At .62 the right guide is named for 88 of 156
# paraphrases and no unrelated search names one (.60: 103). The distance to
# the best keeps a guide that only shares the subject from being named
# beside the one that fits: "share a hub" is .881 for sharing a hub and
# .735 for organising notes in hubs.
UNASKED_SIMILARITY = 0.62
UNASKED_WITHIN = 0.10
UNASKED_WORDS = 2
_RETRY_SECONDS = 60
type _Embed = Callable[[list[str]], list[list[float]]]


def _cache_dir() -> Path:
    if configured := os.environ.get("FASTEMBED_CACHE_PATH"):
        return Path(configured)
    base = os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(base) / "mcp-dispatch" / "fastembed"


def _load() -> _Embed:
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=_MODEL, cache_dir=str(_cache_dir()), threads=2)

    def embed(texts: list[str]) -> list[list[float]]:
        # BGE's FastEmbed output is already L2-normalised.
        return [vector.tolist() for vector in model.embed(texts)]

    return embed


class _Runtime:
    def __init__(self) -> None:
        self.lock = Lock()
        self.embed: _Embed | None = None
        self.retry_at = 0.0


_runtime = _Runtime()


class SkillVectors:
    def __init__(self) -> None:
        self._skills: tuple[Skill, ...] = ()
        self._vectors: list[list[list[float]]] = []

    def scores(self, skills: tuple[Skill, ...], q: str) -> list[float] | None:
        with _runtime.lock:
            if monotonic() < _runtime.retry_at:
                return None
            try:
                if _runtime.embed is None:
                    _runtime.embed = _load()
                if skills != self._skills:
                    headers = [(s.title, s.summary, *s.answers) for s in skills]
                    vectors = iter(_runtime.embed([t for h in headers for t in h]))
                    self._vectors = [list(islice(vectors, len(h))) for h in headers]
                    self._skills = skills
                (query,) = _runtime.embed([_QUERY + q])
            except Exception:
                # A missing file or an unusable ONNX session can first show
                # up during inference. Other registries share the retry wait.
                _runtime.embed = None
                _runtime.retry_at = monotonic() + _RETRY_SECONDS
                return None
            vectors_by_skill = self._vectors
        return [max(sumprod(query, v) for v in group) for group in vectors_by_skill]
