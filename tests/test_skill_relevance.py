"""Retrieval over nine external headers and four library test guides."""

import json
import re
from functools import cache
from pathlib import Path
from statistics import median

import pytest

from mcp_dispatch import Registry
from mcp_dispatch import _skill_meaning as meaning
from mcp_dispatch.command import answer
from mcp_dispatch.index import MemoryIndex, words
from mcp_dispatch.skills import KIND, UNASKED, Skill
from tests.test_registry_skills import Catalogue

DATA = Path(__file__).with_name("data")
HEADERS = json.loads((DATA / "skill_headers.json").read_text(encoding="utf-8"))


def questions() -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for block in (
        (DATA / "skill_questions.txt").read_text(encoding="utf-8").strip().split("\n\n")
    ):
        heading, *lines = block.splitlines()
        groups[heading.removeprefix("[").removesuffix("]")] = lines
    return groups


QUESTIONS = questions()


def test_the_questions_share_at_most_one_word_even_counting_stop_words():
    assert QUESTIONS.keys() - {"unrelated"} == HEADERS.keys()
    assert len(set(QUESTIONS["unrelated"])) >= 40
    for name, header in HEADERS.items():
        words = set(
            re.findall(
                r"[a-z0-9]+",
                " ".join(
                    [name, header["title"], header["summary"], *header["answers"]]
                ).lower(),
            )
        )
        assert len(set(QUESTIONS[name])) >= 8
        for q in QUESTIONS[name]:
            assert len(words.intersection(re.findall(r"[a-z0-9]+", q.lower()))) <= 1, q


@pytest.fixture(scope="module")
def cached_registry():
    if not meaning._cache_dir().is_dir():
        pytest.skip(f"no local skill model cache at {meaning._cache_dir()}")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("HF_HUB_OFFLINE", "1")
        runtime = meaning._Runtime()
        patch.setattr(meaning, "_runtime", runtime)
        try:
            embed = meaning._load()
        except (ValueError, OSError) as exc:
            pytest.skip(f"local skill model unavailable offline: {exc}")

        # Ranking and calibration use the same corpus. Reuse only identical
        # model inputs in this fixture. Each index still scores its own vectors.
        @cache
        def vectors(batch: tuple[str, ...]) -> list[list[float]]:
            return embed(list(batch))

        runtime.embed = lambda texts: [v.copy() for v in vectors(tuple(texts))]
        registry = Registry()
        registry.register("catalogue", Catalogue)
        for name, h in HEADERS.items():
            registry.skills[name] = Skill(
                name, "guides", h["title"], h["summary"], tuple(h["answers"]), (), DATA
            )
        yield registry


@pytest.mark.real_model
@pytest.mark.contract
def test_each_paraphrase_finds_its_guide_within_its_measured_rank(cached_registry):
    # Keep the misses in the corpus. An improvement to one of them cannot
    # mask a regression on a question that already ranked its guide first.
    """Each paraphrase finds its guide within its measured rank."""
    misses = {
        "Could these notes belong together?": 3,
        "Could duplicate notes be merged?": 2,
        "Associate related notebook pages?": 2,
        "Track novels checked out?": 7,
        "Register a library checkout?": 2,
        "Retrieve catalogue entries mentioning whales?": 2,
        "Can librarians find missing volumes?": 3,
    }
    # No guide is close enough to these two: the answer is "No skill matches".
    unanswered = {
        "Which profile belongs to Sam?",
        "Which account identifier belongs to Mira?",
    }
    for name in HEADERS:
        for q in QUESTIONS[name]:
            found = cached_registry.best_skills(q, limit=misses.get(q, 1))
            assert (name in [s.name for s in found]) == (q not in unanswered), q
    for q in unanswered:
        assert cached_registry.best_skills(q, limit=13) == [], q


@pytest.mark.real_model
@pytest.mark.contract
def test_no_unrelated_question_names_a_guide(cached_registry):
    """No unrelated question names a guide."""
    for q in QUESTIONS["unrelated"]:
        assert answer(cached_registry, "search", {"q": q}) == f"books for {q}"


@pytest.mark.real_model
@pytest.mark.contract
def test_an_unrelated_search_for_guides_is_told_that_none_matches(cached_registry):
    """An unrelated search for guides is told that none matches."""
    no_match = 'No skill matches.\nnext: get {"path": "skill/list"} lists them all'
    for q in ("labrador", "labrador vaccination schedule", "French election turnout"):
        assert answer(cached_registry, "search", {"q": q, "t": "skill"}) == no_match
    said = answer(cached_registry, "search", {"q": "share", "t": "skill"})
    assert said.startswith("- share-a-hub ")


@pytest.mark.real_model
@pytest.mark.contract
def test_the_bars_hold_what_was_measured_when_they_were_set(cached_registry):
    """Run with -m real_model -s to print the calibration table."""
    index = MemoryIndex()
    skills = tuple(cached_registry.skills.values())
    for s in skills:
        for piece, text in enumerate((s.title, s.summary, *s.answers)):
            index.put(s.package, KIND, s.name, text, piece)
    right, wrong, unrelated, long_unrelated = [], [], [], []
    first = named = 0
    for name, qs in QUESTIONS.items():
        for q in qs:
            close = index.closest(q)
            assert close is not None
            scores = [close[s.package, KIND, s.name][1] for s in skills]
            enough_words = len(words(q)) >= meaning.UNASKED_WORDS
            if name == "unrelated":
                unrelated.append(max(scores))
                if enough_words:
                    long_unrelated.append(max(scores))
            else:
                i = skills.index(cached_registry.skills[name])
                right.append(scores[i])
                wrong.append(max(scores[:i] + scores[i + 1 :]))
                first += right[-1] > wrong[-1]
                top = sorted(scores, reverse=True)[:UNASKED]
                named += (
                    enough_words
                    and scores[i] > meaning.UNASKED_SIMILARITY
                    and scores[i] > top[0] - meaning.UNASKED_WITHIN
                    and scores[i] >= top[-1]
                )
    asked, unasked = meaning.ASKED_SIMILARITY, meaning.UNASKED_SIMILARITY
    answered = sum(r > asked for r in right)
    wrongly = sum(u > asked for u in long_unrelated)
    for label, values in (
        ("right", right),
        ("best wrong", wrong),
        ("unrelated", unrelated),
        (f"unrelated, {meaning.UNASKED_WORDS}+ words", long_unrelated),
    ):
        print(f"{label}: {min(values):.5f} / {median(values):.5f} / {max(values):.5f}")
    print(f"first: {first}/{len(right)}")
    print(f"asked, above {asked}: right {answered}, unrelated {wrongly}")
    print(f"unasked, above {unasked}: right named {named}")
    # measured on 29 Nov 2026: first 148, answered 154, wrongly 6 of 31,
    # named 88, and .552 the highest unrelated search of two words
    assert first >= 145
    assert answered >= 150 and wrongly <= 8
    assert named >= 80
    assert max(long_unrelated) < unasked - 0.03
