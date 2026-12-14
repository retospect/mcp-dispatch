"""Package development commands used by the CLI.

Read guides and initialize projects offline. For a measured check, install
the development extra, add check_options to the parser and pass its parsed
arguments to check. The host supplies the default plugin group.
"""

from mcp_dispatch._guides import GUIDES, guide, rule
from mcp_dispatch._init import initialize
from mcp_dispatch._review import check, check_options

__all__ = ["GUIDES", "check", "check_options", "guide", "initialize", "rule"]
