"""A few tools, paths behind them, plugins that publish actions and skills."""

from mcp_dispatch import calltext, toon
from mcp_dispatch._execution import Host, Outcome, local_host
from mcp_dispatch._file_plugin import PackageFileHit, package_file_plugin
from mcp_dispatch._package_files import FileDirectory, PackageFiles
from mcp_dispatch._render import render
from mcp_dispatch.dispatch import INITIAL_LIMIT, SKILL_SEARCH, Dispatch, RegistryOptions
from mcp_dispatch.errors import BAD_INPUT, NOT_FOUND, DispatchError, PluginError
from mcp_dispatch.mcp_tools import MountOptions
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

__version__ = "1.3.0"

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
    "MountOptions",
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
    "local_host",
    "package_file_plugin",
    "render",
    "searches",
    "standard_tools",
    "toon",
]
