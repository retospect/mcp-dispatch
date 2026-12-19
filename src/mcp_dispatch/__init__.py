"""A few tools, paths behind them, plugins that publish actions and skills.

A plugin author needs :class:`Plugin`, :func:`action`, :func:`searches`, the
names of the tools and :class:`DispatchError`. A host needs :class:`Dispatch`,
:mod:`calltext` to write a call into a text or to read one out of it, and
:mod:`toon` to serialise flat tabular records for an assistant.
An assistant that builds on this starts with the guide: ``mcp-dispatch guide``.
"""

from mcp_dispatch import calltext, toon
from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch._file_plugin import PackageFileHit, package_file_plugin
from mcp_dispatch._package_files import FileDirectory, PackageFiles
from mcp_dispatch.dispatch import INITIAL_LIMIT, SKILL_SEARCH, Dispatch, RegistryOptions
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, DispatchError, PluginError
from mcp_dispatch.registry import (
    GROUP,
    Action,
    Bound,
    Help,
    Registry,
    build_registry,
)
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import (
    CREATE,
    DESTROY,
    GET,
    SEARCH,
    SHARE,
    Plugin,
    Tool,
    action,
    searches,
    standard_tools,
)

__version__ = "1.1.1"

__all__ = [
    "BAD_INPUT",
    "CREATE",
    "DESTROY",
    "GET",
    "GROUP",
    "INITIAL_LIMIT",
    "NOT_FOUND",
    "SEARCH",
    "SHARE",
    "SKILL_SEARCH",
    "Action",
    "Bound",
    "Dispatch",
    "DispatchError",
    "FileDirectory",
    "Help",
    "Host",
    "Outcome",
    "PackageFileHit",
    "PackageFiles",
    "Plugin",
    "PluginError",
    "Registry",
    "RegistryOptions",
    "Skill",
    "Tool",
    "action",
    "build_registry",
    "calltext",
    "package_file_plugin",
    "searches",
    "standard_tools",
    "toon",
]
