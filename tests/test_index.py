"""The store in memory behind the one search: things of any kind, their pieces,
and how a search finds them, by words and by meaning (a private model fake)."""

from math import sqrt

import pytest

from mcp_dispatch import Dispatch
from mcp_dispatch import _skill_meaning as meaning
from mcp_dispatch.index import Hit, MemoryIndex

DUNE = ("Dune", "a desert planet and its spice", "sandworms cross the open desert")


def shelf(by: str = "words") -> MemoryIndex:
    index = MemoryIndex(by)
    for piece, text in enumerate(DUNE):
        index.put("shelf", "book", "b1", text, piece)
    index.put("shelf", "book", "b2", "Emma")
    index.put("shelf", "map", "m1", "Arrakis, the desert planet")
    index.put("attic", "book", "b9", "A desert diary")
    return index


def refs(hits: list[Hit]) -> list[str]:
    return [hit.ref for hit in hits]


def at_similarity(cuts: dict[str, float], calls: list[list[str]] | None = None):
    """A model for which a text is as close to any search as ``cuts`` says."""

    def embed(texts):
        if calls is not None:
            calls.append(texts)
        vectors = []
        for text in texts:
            v = 1.0 if text.startswith(meaning._QUERY) else cuts.get(text, 0.0)
            vectors.append([v, sqrt(1 - v * v)])
        return vectors

    return embed


CUTS = {DUNE[0]: 0.2, DUNE[1]: 0.5, DUNE[2]: 0.9, "Emma": 0.3, "A desert diary": 0.6}


def test_a_hit_names_the_thing_its_best_piece_its_title_and_its_line():
    found = shelf().search("sandworms")
    assert found == [Hit("shelf", "book", "b1", 2, 2.0, DUNE[0], DUNE[1])]
    assert found.by == "words"
    # a thing of one piece has a title and no line
    assert shelf().search("emma") == [Hit("shelf", "book", "b2", 0, 3.0, "Emma", "")]


def test_a_word_counts_three_in_ref_or_title_one_in_the_line_two_in_the_best_other():
    index = MemoryIndex("words")
    for ref, texts in {
        "in-line": ("Give", "borrow"),
        "in-another": ("Give", "", "borrow"),
        "in-two-others": ("Give", "", "borrow", "borrow"),
        "in-title": ("Borrow",),
        "borrow": ("Give",),
        "in-all": ("Borrow", "borrow", "borrow"),
        "in-none": ("Give", "give", "give"),
    }.items():
        for piece, text in enumerate(texts):
            index.put("shelf", "guide", ref, text, piece)
    found = index.search("how do I borrow")
    assert [(hit.ref, hit.score) for hit in found] == [
        ("in-all", 6.0),
        ("borrow", 3.0),  # before in-title by its ref
        ("in-title", 3.0),
        ("in-another", 2.0),
        ("in-two-others", 2.0),  # the best other piece counts, once
        ("in-line", 1.0),
    ]


def test_a_search_of_no_words_that_say_something_finds_nothing():
    for q in ("", "  ", "how do I", "the of"):
        assert shelf().search(q) == []


def test_a_search_is_for_one_package_or_one_kind_where_it_names_one():
    index = shelf()
    # each counts three: in a title, or in the line and another piece
    assert refs(index.search("desert")) == ["b1", "b9", "m1"]
    assert refs(index.search("desert", kind="book")) == ["b1", "b9"]
    assert refs(index.search("desert", package="shelf")) == ["b1", "m1"]
    assert refs(index.search("desert", package="shelf", kind="book")) == ["b1"]
    assert index.search("desert", kind="film") == []
    assert refs(index.search("desert", limit=2)) == ["b1", "b9"]
    assert refs(index.search("desert", limit=None)) == ["b1", "b9", "m1"]


def test_a_later_text_for_a_piece_replaces_the_earlier_one():
    index = shelf()
    index.put("shelf", "book", "b2", "Persuasion")
    assert index.search("emma") == []
    assert refs(index.search("persuasion")) == ["b2"]
    # another piece of the same thing is added to it
    index.put("shelf", "book", "b2", "a novel by Jane Austen", 1)
    assert index.search("austen") == [
        Hit("shelf", "book", "b2", 1, 1.0, "Persuasion", "a novel by Jane Austen")
    ]


def test_a_thing_that_is_removed_is_gone_with_all_its_pieces():
    index = shelf()
    index.remove("shelf", "book", "b1")
    assert refs(index.search("dune spice sandworms desert")) == ["b9", "m1"]
    index.remove("shelf", "book", "b1")  # and is not missed a second time


def test_a_store_of_words_and_a_search_with_nothing_to_find_load_no_model():
    # conftest fails a test that loads the model
    assert refs(shelf("words").search("desert")) == ["b1", "b9", "m1"]
    index = shelf("meaning")
    assert index.search("desert", kind="film") == []
    assert index.search("  ") == []
    assert index.closest("desert", kind="film") == {}
    with pytest.raises(ValueError, match='by must be "meaning" or "words"'):
        MemoryIndex("vectors")


def test_by_meaning_a_thing_scores_as_its_closest_piece_and_noise_is_left_out(
    monkeypatch,
):
    monkeypatch.setattr(meaning, "_load", lambda: at_similarity(CUTS))
    found = shelf("meaning").search("arid worlds")
    assert found.by == "meaning"
    assert [(hit.ref, hit.piece, hit.score) for hit in found] == [
        ("b1", 2, 0.9),
        ("b9", 0, 0.6),
    ]
    assert (found[0].title, found[0].line) == (DUNE[0], DUNE[1])
    # a thing exactly at the bar is not over it
    monkeypatch.setitem(CUTS, "Emma", meaning.ASKED_SIMILARITY)
    index = shelf("meaning")
    assert refs(index.search("arid worlds")) == ["b1", "b9"]
    # every thing, with no bar applied: what a bar is measured with
    assert index.closest("arid worlds", kind="book") == {
        ("shelf", "book", "b1"): (2, 0.9),
        ("shelf", "book", "b2"): (0, meaning.ASKED_SIMILARITY),
        ("attic", "book", "b9"): (0, 0.6),
    }


def test_things_as_close_as_each_other_come_by_their_words_then_their_refs(
    monkeypatch,
):
    monkeypatch.setattr(meaning, "_load", lambda: at_similarity({}))
    index = MemoryIndex()
    for ref, title in (("c", "Maps"), ("b", "Maps"), ("a", "Charts")):
        index.put("shelf", "book", ref, title)
    monkeypatch.setattr(meaning, "ASKED_SIMILARITY", -1.0)
    assert refs(index.search("old maps")) == ["b", "c", "a"]


def test_a_piece_is_embedded_once_and_again_only_when_its_text_changes(monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr(meaning, "_load", lambda: at_similarity(CUTS, calls))
    index = shelf("meaning")
    ask = [meaning._QUERY + "arid worlds"]
    index.search("arid worlds", kind="book")
    # only the pieces of what the search is for, thing by thing
    assert calls == [[*DUNE, "Emma", "A desert diary"], ask]
    index.search("arid worlds", kind="book")
    index.put("shelf", "book", "b2", "Emma")  # the text it has
    index.search("arid worlds", kind="book")
    assert calls[2:] == [ask, ask]
    index.put("shelf", "book", "b2", "Persuasion")
    index.search("arid worlds")
    assert calls[4:] == [["Persuasion", "Arrakis, the desert planet"], ask]


def test_without_the_model_a_store_answers_by_words_and_says_so(monkeypatch):
    def missing():
        raise OSError("damaged model")

    monkeypatch.setattr(meaning, "_load", missing)
    index = shelf("meaning")
    found = index.search("desert")
    assert found.by == "words" and refs(found) == ["b1", "b9", "m1"]
    assert index.closest("desert") is None


def test_the_guides_of_a_package_are_things_of_the_registrys_store(stock):
    host = Dispatch(skill_search="words")
    assert host.registry.index.search("delivery") == []
    host.add("stock", stock)
    guide = host.registry.skills["keep-stock"]
    # its title, its summary and each of its answers are its pieces
    assert host.registry.index.search("delivery", kind="skill") == [
        Hit("stock", "skill", "keep-stock", 3, 2.0, guide.title, guide.summary)
    ]
    assert host.best_skills("delivery") == [guide]
    # a guide that is no longer installed is not found by the next search
    del host.registry.skills["keep-stock"]
    host.registry.skills["other"] = guide
    assert host.best_skills("delivery") == [guide]
    assert host.registry.index.search("delivery", kind="skill") == [
        Hit("stock", "skill", "keep-stock", 3, 2.0, guide.title, guide.summary)
    ]
