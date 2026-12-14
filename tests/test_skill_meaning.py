"""Skill searches through the host and the search tool, with a private model fake."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from math import sqrt
from pathlib import Path
from threading import Barrier, Lock
from time import sleep

import pytest

from mcp_dispatch import Dispatch, Registry
from mcp_dispatch import _skill_meaning as meaning
from mcp_dispatch.command import answer
from mcp_dispatch.skills import Skill
from tests.test_registry_skills import Catalogue


def guide(name: str, title: str = "Title") -> Skill:
    return Skill(name, "howto", title, "Summary", ("First?", "Second?"), (), Path(name))


def search(registry, q, **arguments):
    return answer(registry, "search", {"q": q, **arguments})


def test_nothing_is_loaded_before_the_first_search_that_needs_a_guide(
    stock, monkeypatch
):
    calls = []

    def load():
        calls.append("load")
        return lambda texts: [[1.0] for _ in texts]

    monkeypatch.setattr(meaning, "_load", load)
    host = Dispatch()
    assert host.best_skills("inventory") == []
    host.add("stock", stock)
    host.registry.help("search")
    host.skill("keep-stock")
    host.registry.resolve("search", {"q": "inventory"})
    host.add("catalogue", Catalogue)
    assert search(host.registry, "gloves", t="book") == "books for gloves"
    assert host.best_skills("inventory", limit=0) == []
    assert calls == []
    assert search(host.registry, "inventory", t="skill").startswith("- keep-stock")
    assert host.best_skills("supplies") == [host.registry.skills["keep-stock"]]
    assert calls == ["load"]


def test_nothing_is_loaded_when_the_host_opts_for_words(stock):
    host = Dispatch(skill_search="words")
    host.add("stock", stock)
    assert search(host.registry, "delivery", t="skill").startswith("- keep-stock")
    assert "unavailable" not in search(host.registry, "anything", t="skill")
    assert host.best_skills("replenishment") == []


def test_the_host_refuses_an_unknown_skill_search_mode():
    with pytest.raises(ValueError, match='skill_search must be "meaning" or "words"'):
        Registry(skill_search="other")


def test_each_header_text_can_win_and_words_then_names_break_similarity_ties(
    monkeypatch,
):
    calls = []
    winners = {"Closest title", "Closest summary", "Closest answer"}

    def embed(texts):
        calls.append(texts)
        return [
            [1.0, 0.0] if t in winners or t.startswith(meaning._QUERY) else [0.0, 1.0]
            for t in texts
        ]

    monkeypatch.setattr(meaning, "_load", lambda: embed)
    host = Dispatch()
    guides = [
        guide("z", "Closest title"),
        replace(guide("y"), summary="Closest summary"),
        replace(guide("x"), answers=("Ignored?", "Closest answer")),
        guide("irrelevant", "lower score"),
    ]
    host.registry.skills.update((s.name, s) for s in guides)
    # a guide with no text near the search is no match, however many are asked for
    assert [s.name for s in host.best_skills("y", 4)] == ["y", "x", "z"]
    assert calls == [
        [t for s in guides for t in (s.title, s.summary, *s.answers)],
        [meaning._QUERY + "y"],
    ]
    assert search(host.registry, "y", t="skill").splitlines()[0].startswith("- y ")
    assert calls[-1] == [meaning._QUERY + "y"]
    assert len(calls) == 3
    # A plugin registered after a first search must participate immediately.
    host.registry.skills["a"] = guide("a", "Closest title")
    assert host.best_skills("a")[0].name == "a"
    assert len(calls) == 5


def at_similarity(cuts: dict[str, float]):
    """A model for which a guide's title is as close to any search as ``cuts``
    says, and every other text is far from it."""

    def embed(texts):
        vectors = []
        for text in texts:
            v = 1.0 if text.startswith(meaning._QUERY) else cuts.get(text, 0.0)
            vectors.append([v, sqrt(1 - v * v)])
        return vectors

    return embed


def test_a_guide_must_clear_the_bar_of_the_search_it_answers(monkeypatch):
    # a guide exactly at a bar is not over it
    cuts = {
        "far": meaning.ASKED_SIMILARITY,
        "near": meaning.UNASKED_SIMILARITY,
        "close": meaning.UNASKED_SIMILARITY + 0.1,
    }
    monkeypatch.setattr(meaning, "_load", lambda: at_similarity(cuts))
    registry = Registry()
    for name in cuts:
        registry.skills[name] = guide(name, name)
    # where the guides alone answer, the search is one for guides, with or
    # without `t`, and one word is enough
    for arguments in ({}, {"t": "skill"}):
        said = search(registry, "unseen", **arguments)
        assert said.splitlines()[:2] == [
            "- close (howto): close: Summary",
            "- near (howto): near: Summary",
        ]
        assert "- far " not in said
    assert [s.name for s in registry.best_skills("unseen", 5)] == ["close", "near"]
    # beside another package only what fits well is named
    registry.register("catalogue", Catalogue)
    said = search(registry, "unseen task")
    assert "books for unseen task" in said and "- close " in said
    assert "- near " not in said and "- far " not in said
    assert "- near " in search(registry, "unseen task", t="skill")
    for n in range(4):
        registry.skills[str(n)] = guide(str(n), "close")
    assert search(registry, "unseen task").count("(howto)") == 3
    assert search(registry, "unseen task", t="skill", limit=7).count("(howto)") == 6


def test_beside_other_packages_a_guide_far_behind_the_best_is_not_named(monkeypatch):
    # both are over the bar; the second only shares the subject of the first
    cuts = {"fits": 0.9, "related": 0.9 - meaning.UNASKED_WITHIN - 0.01}
    assert cuts["related"] > meaning.UNASKED_SIMILARITY
    monkeypatch.setattr(meaning, "_load", lambda: at_similarity(cuts))
    registry = Registry()
    for name in cuts:
        registry.skills[name] = guide(name, name)
    registry.register("catalogue", Catalogue)
    said = search(registry, "unseen task")
    assert "- fits " in said and "- related " not in said
    asked = search(registry, "unseen task", t="skill")
    assert "- fits " in asked and "- related " in asked
    registry.skills["also"] = guide("also", "also")
    cuts["also"] = 0.9 - meaning.UNASKED_WITHIN + 0.01
    assert "- also " in search(registry, "unseen task")


def test_one_word_beside_other_packages_names_no_guide_and_loads_nothing(
    monkeypatch,
):
    calls = []

    def load():
        calls.append("load")
        return lambda texts: [[1.0] for _ in texts]

    monkeypatch.setattr(meaning, "_load", load)
    registry = Registry()
    registry.skills["stock"] = guide("stock")
    registry.register("catalogue", Catalogue)
    # a word alone is close to every guide that has it; "the" is no word
    for q in ("stock", "the stock", "what is stock"):
        assert search(registry, q) == f"books for {q}"
    assert calls == []
    assert "- stock " in search(registry, "stock levels")
    assert calls == ["load"]


def test_a_search_for_guides_that_none_is_close_to_says_no_skill_matches(
    monkeypatch,
):
    monkeypatch.setattr(meaning, "_load", lambda: at_similarity({}))
    registry = Registry()
    registry.skills["stock"] = guide("stock")
    no_match = 'No skill matches.\nnext: get {"path": "skill/list"} lists them all'
    assert search(registry, "labrador", t="skill") == no_match
    assert search(registry, "labrador") == no_match
    assert registry.best_skills("labrador") == []
    registry.register("catalogue", Catalogue)
    assert search(registry, "labrador", t="skill") == no_match
    assert search(registry, "labrador exercise") == "books for labrador exercise"


def test_a_search_without_the_model_answers_by_words_and_says_so_once(monkeypatch):
    calls = []

    def missing():
        calls.append("load")
        raise OSError("damaged model")

    monkeypatch.setattr(meaning, "_load", missing)
    registry = Registry()
    registry.skills["lend"] = guide("lend", "Lend books")
    assert registry.best_skills("borrow") == []
    note = "Guide search used shared words because the meaning model was unavailable."
    for said in (search(registry, "lend", t="skill"), search(registry, "lend")):
        assert said.startswith("- lend ") and said.splitlines().count(note) == 1
    registry.register("catalogue", Catalogue)
    # one word beside another package asks no model, so nothing is said of it
    for q, found in (("lend books", True), ("old books", False), ("dune", False)):
        said = search(registry, q)
        assert said.splitlines().count(note) == (len(q.split()) > 1)
        assert ("- lend " in said) == found
        assert f"books for {q}" in said
    assert calls == ["load"]


def test_other_hosts_share_a_failed_load_and_search_recovers_after_the_wait(
    monkeypatch,
):
    now = 100.0
    monkeypatch.setattr(meaning, "monotonic", lambda: now)
    attempts = []

    def load():
        attempts.append(now)
        if len(attempts) == 1:
            raise OSError("missing files")
        return lambda texts: [[1.0] for _ in texts]

    monkeypatch.setattr(meaning, "_load", load)
    for elapsed in (0, meaning._RETRY_SECONDS - 1, 1):
        now += elapsed
        host = Registry()
        host.skills["stock"] = guide("stock")
        said = search(host, "inventory", t="skill")
        assert ("unavailable" in said) == (len(attempts) == 1)
    assert attempts == [100.0, 100.0 + meaning._RETRY_SECONDS]
    assert said.startswith("- stock ")


def test_two_searches_at_once_load_the_model_once_and_serialize_inference(monkeypatch):
    start = Barrier(2)
    activity = Lock()
    counts: Counter[str] = Counter()

    def embed(texts):
        assert activity.acquire(blocking=False)
        try:
            counts["inference"] += 1
            sleep(0.01)
            return [[1.0] for _ in texts]
        finally:
            activity.release()

    def load():
        counts["load"] += 1
        sleep(0.01)
        return embed

    monkeypatch.setattr(meaning, "_load", load)
    registry = Registry()
    registry.skills["stock"] = guide("stock")

    def ask(q):
        start.wait(timeout=2)
        return registry.best_skills(q)

    with ThreadPoolExecutor(2) as pool:
        assert (
            list(pool.map(ask, ["first", "second"])) == [[registry.skills["stock"]]] * 2
        )
    assert counts == {"load": 1, "inference": 3}


def test_model_files_follow_fastembed_then_xdg_then_the_home_cache(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("FASTEMBED_CACHE_PATH", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    assert meaning._cache_dir() == tmp_path / ".cache/mcp-dispatch/fastembed"
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    assert meaning._cache_dir() == tmp_path / "xdg/mcp-dispatch/fastembed"
    monkeypatch.setenv("FASTEMBED_CACHE_PATH", str(tmp_path / "image"))
    assert meaning._cache_dir() == tmp_path / "image"
    assert list(tmp_path.iterdir()) == []


def test_scoped_search_keeps_the_embedding_cache_and_ranks_only_permitted_guides(
    monkeypatch,
):
    """A hidden best match cannot push an allowed result below the relative bar."""
    from mcp_dispatch import Host, Outcome

    embedded = []
    vectors = at_similarity({"private": 1.0, "visible": 0.7})

    def embed(texts):
        embedded.extend(texts)
        return vectors(texts)

    monkeypatch.setattr(meaning, "_load", lambda: embed)
    host = Dispatch()
    host.add("catalogue", Catalogue)
    host.registry.skills.update(
        {name: guide(name, name) for name in ("private", "visible")}
    )

    def ask(privileged):
        def visible(tool, path):
            return privileged or path != "howto/private"

        policy = Host(
            visible, lambda _: None, lambda bound: Outcome("read", bound.invoke(None))
        )
        (results,) = host.execute("search", {"q": "unseen task"}, host=policy)
        assert results.status == "read"
        return results.payload

    assert "- private " in ask(True)
    limited = ask(False)
    assert "- visible " in limited and "private" not in limited
    assert "- private " in ask(True)
    assert embedded.count("private") == embedded.count("visible") == 1
