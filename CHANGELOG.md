# Changelog

## Unreleased

- Lifted out of Reticula (`reticula_mcp.dispatch`, 0.6.0 in development).
- The tools are the host's: `Dispatch(tools)` or the standard set `get`, `create`, `destroy`, `share`. An action's tag names its tool. A tag for a tool the host does not have, or a plugin that cannot be loaded, stops the start.
- The search is a tool of its own, `search`, always there, and takes no path: `search {"q": "...", "t": "<kind>"}`.
- Skills are markdown files with a header (`title`, `summary`, `answers`). A running host reads the generated `skills/index.json` and a skill's text only when asked.
- `Dispatch`: a host in a few lines, with an initial message built from parts and limited in size.
- `mcp-dispatch guide`, `check`, `update`, `help`. The check never prints `ok` for a project in which no plugin was found.
- `mcp-dispatch call <tool> [<path>] [<key>=<value> ...]` makes a call without a client; a host names what its actions get as `call` under `[tool.mcp-dispatch]`.
- Licence: MIT.
