"""Retrieval over nine external headers and four library test guides."""

import json
import re
from pathlib import Path
from statistics import median

import pytest

from mcp_dispatch import Registry
from mcp_dispatch import _skill_meaning as meaning
from mcp_dispatch.command import answer
from mcp_dispatch.skills import Skill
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
            runtime.embed = meaning._load()
        except (ValueError, OSError) as exc:
            pytest.skip(f"local skill model unavailable offline: {exc}")
        registry = Registry()
        registry.register("catalogue", Catalogue)
        for name, h in HEADERS.items():
            registry.skills[name] = Skill(
                name, "guides", h["title"], h["summary"], tuple(h["answers"]), (), DATA
            )
        yield registry


@pytest.mark.real_model
def test_each_paraphrase_finds_its_guide_within_its_measured_rank(cached_registry):
    # Keep the misses in the corpus. An improvement to one of them cannot
    # mask a regression on a question that already ranked its guide first.
    misses = {
        "Which account identifier belongs to Mira?": 2,
        "Could these notes belong together?": 3,
        "Could duplicate notes be merged?": 2,
        "Associate related notebook pages?": 2,
        "Track novels checked out?": 7,
        "Register a library checkout?": 2,
        "Retrieve catalogue entries mentioning whales?": 2,
        "Can librarians find missing volumes?": 3,
    }
    for name in HEADERS:
        for q in QUESTIONS[name]:
            found = cached_registry.best_skills(q, limit=misses.get(q, 1))
            assert name in [s.name for s in found], q


@pytest.mark.real_model
def test_no_unrelated_question_names_a_guide(cached_registry):
    for q in QUESTIONS["unrelated"]:
        assert answer(cached_registry, "search", {"q": q}) == f"books for {q}"


@pytest.mark.real_model
@pytest.mark.parametrize(
    "instruction", ["", meaning._QUERY], ids=["plain", "instructed"]
)
def test_the_measured_cut_keeps_unrelated_searches_below_it(
    cached_registry, monkeypatch, instruction
):
    """Run with -m real_model -s to print both calibration tables."""
    monkeypatch.setattr(meaning, "_QUERY", instruction)
    vectors = meaning.SkillVectors()
    skills = tuple(cached_registry.skills.values())
    right, wrong, unrelated = [], [], []
    first = 0
    for name, qs in QUESTIONS.items():
        for q in qs:
            scores = vectors.scores(skills, q)
            assert scores is not None
            if name == "unrelated":
                unrelated.append(max(scores))
            else:
                i = skills.index(cached_registry.skills[name])
                right.append(scores[i])
                wrong.append(max(scores[:i] + scores[i + 1 :]))
                first += right[-1] > wrong[-1]
    bar = meaning.UNASKED_SIMILARITY if instruction else 0.86
    print("query:", instruction or "(plain)")
    for label, values in (
        ("right", right),
        ("best wrong", wrong),
        ("unrelated", unrelated),
    ):
        print(f"{label}: {min(values):.5f} / {median(values):.5f} / {max(values):.5f}")
    print(f"first: {first}/{len(right)}; above {bar}: {sum(r > bar for r in right)}")
    assert max(unrelated) < bar
    assert any(r > bar for r in right)
