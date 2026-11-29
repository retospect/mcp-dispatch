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
# tests/data: 13 guides, 156 paraphrases and 40 unrelated searches.
# With the instruction: 148 right guides first, unrelated max .76444;
# > .77 keeps 4 right guides. Plain: 145 first, max .85382, > .86 keeps 2.
UNASKED_SIMILARITY = 0.77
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
