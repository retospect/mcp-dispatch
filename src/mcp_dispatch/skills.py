"""Skills: how-to guides a plugin ships beside its code, and the package that
reads them.

A skill is a markdown file in ``skills/`` beside the plugin's module. It says
which paths to call, in which order and why. It holds no parameter lists:
those come from the actions' signatures and docstrings (registry.py). Every
example call in a skill has one shape, the tool followed by its JSON, so they
can be found and checked against the signatures.

The file starts with a header, which is what the search matches::

    ---
    title: Share a hub
    summary: give another person access to a group of notes
    answers:
      - how do I let a colleague read my notes?
      - how do I stop sharing a hub?
    ---

``answers`` are the questions the skill answers, in the words of whoever
would ask. Other keys are allowed and ignored.

A host reads the headers from the files themselves when a package is
registered, and a skill's text only when it is asked for. Nothing is
generated from them: ``mcp-dispatch check`` reads the same files.
"""

from __future__ import annotations

import re as re
import threading as threading
from collections.abc import Iterable
from collections.abc import Iterator as Iterator
from collections.abc import Sequence as Sequence
from dataclasses import dataclass as dataclass
from pathlib import Path as Path
from typing import TYPE_CHECKING as TYPE_CHECKING
from typing import Any

from mcp_dispatch import calltext
from mcp_dispatch._guide import KIND as KIND
from mcp_dispatch._guide import UNASKED as UNASKED
from mcp_dispatch._guide import Skill as Skill
from mcp_dispatch._guide import _SkillSearch as _SkillSearch
from mcp_dispatch._guide import split as split
from mcp_dispatch._skill_files import _GET_DOC, _LIST_DOC, _skill_text
from mcp_dispatch._skill_files import NAME_RULE as NAME_RULE
from mcp_dispatch._skill_files import STANDARD_NAMES as STANDARD_NAMES
from mcp_dispatch._skill_files import _guide_answer as _guide_answer
from mcp_dispatch._skill_files import example_calls as example_calls
from mcp_dispatch._skill_files import files as files
from mcp_dispatch._skill_files import line as line
from mcp_dispatch._skill_files import read as read
from mcp_dispatch._skill_files import scan as scan
from mcp_dispatch._skill_meaning import UNASKED_SIMILARITY as UNASKED_SIMILARITY
from mcp_dispatch._skill_meaning import UNASKED_WITHIN as UNASKED_WITHIN
from mcp_dispatch._skill_meaning import UNASKED_WORDS as UNASKED_WORDS
from mcp_dispatch._tags import SEARCH as SEARCH
from mcp_dispatch.errors import NOT_FOUND as NOT_FOUND
from mcp_dispatch.errors import DispatchError as DispatchError
from mcp_dispatch.index import MemoryIndex
from mcp_dispatch.index import words as words
from mcp_dispatch.tags import Plugin, action, searches

# ------------------------------------------------------------------ the search


def rank(skills: Iterable[Skill], q: str) -> list[Skill]:
    """The skills that match a task said in plain words, best first. A word in
    the name or title counts three, in the best matching answer two, in the
    summary one."""
    return _SkillSearch(MemoryIndex("words")).matches(skills, q)[0]


def skills_plugin(read: str) -> type[Plugin]:
    """The skill package of a host whose reading tool is called ``read``."""
    get_one = calltext.render(read, {"path": "skill/get", "name": "<name>"})
    read_one = f"next: {get_one} reads one"
    list_all = calltext.render(read, {"path": "skill/list"})

    class Skills(Plugin):
        """How-to guides: which calls to make for a task, in which order, and why."""

        @action(read)
        def list(self, call: Any) -> str:
            skills = self.registry.skills
            if not skills:
                return "No skills are installed here."
            return "\n".join([*(line(s) for s in skills.values()), read_one])

        list.__doc__ = _LIST_DOC.format(read=read)

        @action(read)
        def get(self, call: Any, *, name: str) -> str:
            return _skill_text(self.registry, name, list_all)

        get.__doc__ = _GET_DOC.format(read=read)

        @searches(kinds=[KIND])
        def search(
            self, call: Any, *, q: str, t: str | None = None, limit: int = 5
        ) -> str:
            """Find how-to guides for a task described in your own words.

            Args:
                q: The task in plain words, e.g. "share a hub with a colleague".
                t: Ask for the guides alone, e.g. "skill". Left out, everything
                    installed is searched, and up to three closely matching guides
                    are shown alongside other results.
                limit: How many guides at most, e.g. 3.

            Returns:
                The best matches, one line each: name, package, title and what
                the guide is for.

            Example:
                search {"t": "skill", "q": "share a hub with a colleague"}
            """
            return _guide_answer(self.registry, q, t, limit)

    return Skills
