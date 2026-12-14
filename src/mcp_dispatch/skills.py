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
from typing import Any as Any

from mcp_dispatch import calltext as calltext
from mcp_dispatch._guide import KIND as KIND
from mcp_dispatch._guide import UNASKED as UNASKED
from mcp_dispatch._guide import Skill as Skill
from mcp_dispatch._guide import _SkillSearch as _SkillSearch
from mcp_dispatch._guide import split as split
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
from mcp_dispatch._tags import action as action
from mcp_dispatch._tags import searches as searches
from mcp_dispatch.errors import NOT_FOUND as NOT_FOUND
from mcp_dispatch.errors import DispatchError as DispatchError
from mcp_dispatch.index import MemoryIndex
from mcp_dispatch.index import words as words
from mcp_dispatch.registry import Plugin as Plugin
from mcp_dispatch.registry import skills_plugin as skills_plugin

# ------------------------------------------------------------------ the search


def rank(skills: Iterable[Skill], q: str) -> list[Skill]:
    """The skills that match a task said in plain words, best first. A word in
    the name or title counts three, in the best matching answer two, in the
    summary one."""
    return _SkillSearch(MemoryIndex("words")).matches(skills, q)[0]
