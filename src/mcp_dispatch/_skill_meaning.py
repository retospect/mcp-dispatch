"""The process owns the model. Each store in memory owns its vectors (index.py)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from importlib.util import find_spec
from pathlib import Path
from threading import Lock
from time import monotonic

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
type Embedder = Callable[[list[str]], list[list[float]]]
type _Embed = Embedder


def _cache_dir() -> Path:
    if _runtime.cache_dir is not None:
        return _runtime.cache_dir
    if cfg := os.environ.get("FASTEMBED_CACHE_PATH"):
        return Path(cfg)
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "mcp-dispatch" / "fastembed"


def _load() -> _Embed:
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=_MODEL, cache_dir=str(_cache_dir()), threads=2)
    return lambda texts: [vector.tolist() for vector in model.embed(texts)]


class _Runtime:
    def __init__(self) -> None:
        self.lock = Lock()
        self.embed: _Embed | None = None
        self.cache_dir: Path | None = None
        self.retry_at = 0.0
        self.generation = 0


_runtime = _Runtime()


def generation() -> tuple[int, int]:
    """Identify the active embedder configuration for cache invalidation."""
    with _runtime.lock:
        return id(_runtime), _runtime.generation


def available() -> bool:
    """Return whether semantic skill search has an embedder or FastEmbed."""
    with _runtime.lock:
        if _runtime.embed is not None:
            return True
    if "fastembed" in sys.modules:
        return sys.modules["fastembed"] is not None
    try:
        return find_spec("fastembed") is not None
    except (ImportError, ValueError):
        return False


def configure_meaning(
    *, embedder: Embedder | None = None, cache_dir: str | Path | None = None
) -> None:
    """Set a custom skill embedder or FastEmbed cache directory."""
    with _runtime.lock:
        if cache_dir is not None:
            _runtime.cache_dir = Path(cache_dir)
            _runtime.embed = None if embedder is None else _runtime.embed
        if embedder is not None:
            _runtime.embed = embedder
        _runtime.retry_at, _runtime.generation = 0.0, _runtime.generation + 1


def reset_meaning() -> None:
    """Restore default skill-meaning embedder, cache directory and retry state."""
    with _runtime.lock:
        _runtime.embed = _runtime.cache_dir = None
        _runtime.retry_at, _runtime.generation = 0.0, _runtime.generation + 1


def embedded_snapshot(
    texts: list[str], q: str
) -> tuple[list[list[float]], list[float], tuple[int, int]] | None:
    """Vectors of ``texts``, ``q``, and active generation under one lock."""
    with _runtime.lock:
        if monotonic() < _runtime.retry_at:
            return None
        try:
            _runtime.embed = _runtime.embed or _load()
            vectors = _runtime.embed(texts) if texts else []
            (query,) = _runtime.embed([_QUERY + q])
            gen = (id(_runtime), _runtime.generation)
        except Exception:
            _runtime.embed = None
            _runtime.retry_at = monotonic() + _RETRY_SECONDS
            _runtime.generation += 1
            return None
    return vectors, query, gen


def embedded(texts: list[str], q: str) -> tuple[list[list[float]], list[float]] | None:
    """Vectors of ``texts`` and ``q``, or None while the model is unavailable."""
    snap = embedded_snapshot(texts, q)
    return None if snap is None else (snap[0], snap[1])
