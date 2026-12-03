"""A host that owns the name `skill`: `builtin_skills=False` leaves the library's
own guide package out."""

from __future__ import annotations

from typing import Any

import pytest

from mcp_dispatch import GET, Dispatch, Plugin, Registry, action, searches
from mcp_dispatch.check import integrity, plugins, problems
from mcp_dispatch.command import answer


class Skills(Plugin):
    """The host's own skills, which it keeps in a database."""

    @action(GET)
    def show(self, call: Any, *, name: str) -> str:
        """Show one of the host's skills.

        Args:
            name: The skill's name, e.g. "wiring".

        Returns:
            The skill's text.

        Example:
            get {"path": "skill/show", "name": "wiring"}
        """
        return f"the skill {name}"

    @searches(kinds=["skill"])
    def find(self, call: Any, *, q: str, t: str | None = None) -> str:
        """Find the host's skills by a word.

        Args:
            q: A word of the name, e.g. "wiring".
            t: The kind, e.g. "skill".

        Returns:
            One line per skill.

        Example:
            search {"q": "wiring", "t": "skill"}
        """
        return f"skills for {q}"


def host() -> Dispatch:
    dispatch = Dispatch(builtin_skills=False)
    dispatch.add("skill", Skills)
    return dispatch


def test_the_library_keeps_the_name_skill_unless_the_host_asks_for_it_back():
    with pytest.raises(ValueError, match="package 'skill' is registered already"):
        Dispatch().add("skill", Skills)
    assert Registry().builtin_skills == "skill"
    assert Dispatch().registry.builtin_skills == "skill"
    assert Dispatch().registry.names() == ["skill"]


def test_a_host_that_leaves_the_guide_package_out_can_register_its_own_skill():
    dispatch = host()
    assert dispatch.registry.builtin_skills is None
    assert Registry(builtin_skills=False).names() == []
    assert dispatch.registry.names() == ["skill"]
    assert dispatch.registry.skills == {}
    assert dispatch.registry.packages["skill"].actions.keys() == {"show"}


def test_the_hosts_own_skill_package_is_shown_in_help_with_no_guide_installed():
    registry = host().registry
    assert [p.name for p in registry.shown()] == ["skill"]
    assert "skill" in answer(registry, "get", {"path": "?"})
    assert "Show one of the host's skills." in answer(
        registry, "get", {"path": "skill/?"}
    )


def test_the_hosts_own_skill_package_is_listed_by_searchers_and_takes_the_kind():
    registry = host().registry
    assert [a.package for a in registry.searchers()] == ["skill"]
    assert answer(registry, "search", {"q": "wiring", "t": "skill"}) == (
        "skills for wiring"
    )
    assert answer(registry, "search", {"q": "wiring"}) == "skills for wiring"
    assert answer(registry, "get", {"path": "skill/show", "name": "wiring"}) == (
        "the skill wiring"
    )


def test_a_search_beside_other_packages_asks_the_hosts_skill_package_like_any():
    class Shelf(Plugin):
        """Books on a shelf."""

        @searches(kinds=["book"])
        def find(self, call: Any, *, q: str, t: str | None = None) -> str:
            """Find books.

            Args:
                q: A word of the title, e.g. "dune".
                t: The kind, e.g. "book".

            Returns:
                One line per book.

            Example:
                search {"q": "dune", "t": "book"}
            """
            return f"books for {q}"

    dispatch = host()
    dispatch.add("shelf", Shelf)
    said = answer(dispatch.registry, "search", {"q": "wiring"})
    assert said == "[shelf]\nbooks for wiring\n\n[skill]\nskills for wiring"


def test_the_check_looks_at_the_hosts_own_skill_package():
    dispatch = host()
    assert [p.name for p in plugins(dispatch.registry)] == ["skill"]
    assert problems(dispatch) == []
    assert integrity({"skill": Skills}, builtin_skills=False) == []
    assert [p.name for p in plugins(Dispatch().registry)] == []


def test_the_library_guides_are_not_there_for_a_host_that_left_them_out():
    registry = host().registry
    assert "[error:NotFound]" in answer(registry, "get", {"path": "skill/list"})
    assert "[error:NotFound]" in answer(registry, "get", {"path": "skill/get"})
