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

import inspect as inspect
from collections.abc import Callable as Callable
from collections.abc import Mapping as Mapping
from collections.abc import Sequence as Sequence
from dataclasses import dataclass as dataclass
from pathlib import Path as Path
from types import ModuleType as ModuleType
from typing import TYPE_CHECKING as TYPE_CHECKING
from typing import Any as Any
from typing import TypeVar as TypeVar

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
from mcp_dispatch.registry import Plugin as Plugin
from mcp_dispatch.registry import Registry as Registry
