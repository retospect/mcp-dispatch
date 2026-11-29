# Changelog

## 0.1.1 (29 Nov 2026)

The first release on PyPI.

- A search whose `t` holds several kinds (`"paper,memory"`) or means every kind (`"*"`, `"all"`, `"any"`) is refused with the calls to send. It used to go to the package that takes any kind, as one kind of that name.
- The package passes `mypy --strict`, and the project's own mypy run holds it to that.

## 0.1.0 (29 Nov 2026)

Tagged, not published: the publish job named no environment and PyPI's trusted publisher is bound to `pypi`. Pre-alpha: the interface may change with any release before 1.0; a release that changes it raises the second number, so a plugin that asks for `>=0.1.1,<0.2` keeps working until then.

- Lifted out of Reticula (`reticula_mcp.dispatch`, 0.6.0 in development).
- The tools are the host's: `Dispatch(tools)` or the standard set `get`, `create`, `destroy`, `share`. An action's tag names its tool. A tag for a tool the host does not have, or a plugin that cannot be loaded, stops the start.
- The search is a tool of its own, `search`, always there, and takes no path: `search {"q": "...", "t": "<kind>"}`.
- Skills are markdown files with a header (`title`, `summary`, `answers`). A running host reads the generated `skills/index.json` and a skill's text only when asked.
- `Dispatch`: a host in a few lines, with an initial message built from parts and limited in size.
- `mcp-dispatch guide`, `check`, `update`, `help`. The check never prints `ok` for a project in which no plugin was found.
- `mcp-dispatch call <tool> [<path>] [<key>=<value> ...]` makes a call without a client; a host names what its actions get as `call` under `[tool.mcp-dispatch]`. The function is called for each call; a context manager it returns is entered for that one call, so that a refusal rolls a transaction back.
- A search that names no kind asks every package. The how-to guides answer there only when one shares two words with what was asked, three at most, and say nothing otherwise; `"t": "skill"` asks for them alone.
- The host guide says that a call which has to come first is named in the search's description too. Measured on Reticula 0.6.0 (Haiku, 30 runs an arm, one batch): with the search as a tool of its own, the start call came first in 58 of 90 conversations that began with one plain request, and in 90 of 90 once the search's description said so.
- `mcp_dispatch.trials`: the runner for trials with assistants that have never seen a project. A session has the file tools and a shell, or the tools of an MCP server and nothing else; a conversation can be resumed for its next turn or ended after its first answered call. A project's kit (scenarios, starting state, judging) builds on it.
- Licence: MIT.
