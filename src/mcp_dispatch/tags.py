"""What a plugin author imports: the tag, the parent class, the tools' names.

A plugin is a class deriving from :class:`Plugin`. A method is published, as an
action, only if it carries :func:`action`; every other method is internal. An
action is ``def name(self, call, *, <typed parameters>) -> str``, where
``call`` is whatever the host hands to every call (its connection, who is
calling). One method may carry :func:`searches` instead: the package's part of
the search.

The tools are the host's: it hands the registry a list of :class:`Tool` and a
tag names one of them. :func:`standard_tools` is the set to use unless there
is a reason not to. The ``search`` tool is the dispatcher's own and is always
there.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from mcp_dispatch._tags import CREATE as CREATE
from mcp_dispatch._tags import DESTROY as DESTROY
from mcp_dispatch._tags import GET as GET
from mcp_dispatch._tags import SEARCH as SEARCH
from mcp_dispatch._tags import SEARCH_DESCRIPTION as SEARCH_DESCRIPTION
from mcp_dispatch._tags import SHARE as SHARE
from mcp_dispatch._tags import STANDARD_DESCRIPTIONS as STANDARD_DESCRIPTIONS
from mcp_dispatch._tags import TAG_ATTR as TAG_ATTR
from mcp_dispatch._tags import F as F
from mcp_dispatch._tags import Tag as Tag
from mcp_dispatch._tags import Tool as Tool
from mcp_dispatch._tags import action as action
from mcp_dispatch._tags import searches as searches
from mcp_dispatch._tags import standard_tools as standard_tools

if TYPE_CHECKING:
    from mcp_dispatch._guide import Registry


class Plugin:
    """Parent of every plugin: a namespace for a package's actions.

    One instance is made when the host starts and serves every caller, so it
    holds nothing about any call. ``registry`` is the registry it was
    registered with. Skills are markdown files in ``skills/`` beside the
    module that defines the class.

    An action is a tagged method of the class, ``def name(self, call, *,
    ...)``, or a tagged function of a module the class names in ``modules``,
    ``def name(call, *, ...)``. The tag marks a function and changes nothing
    else: a test calls it as the dispatcher does. Only functions a module
    defines itself are taken, not those it imports.
    """

    registry: Registry
    #: the modules whose tagged functions are this package's actions
    modules: Sequence[ModuleType] = ()

    @classmethod
    def skills_dir(cls) -> Path | None:
        """Return the directory of skill files beside the plugin, if present."""
        try:
            found = Path(inspect.getfile(cls)).parent / "skills"
        except (TypeError, OSError):
            return None  # a class that no file defines has no skills beside it
        return found if found.is_dir() else None
