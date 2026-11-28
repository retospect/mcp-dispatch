# labkit

The lab's MCP server. Assistants connect to it and look up or change what the lab runs on.

- `uv sync` installs, `uv run pytest` tests, `uv run python -m labkit.host` serves.
- This project builds on mcp-dispatch. Before you write or change a plugin, read `uv run mcp-dispatch guide`; before you finish, `uv run mcp-dispatch check` must print ok.
- What an action gets as `call` is the lab's `Store` (`src/labkit/store.py`): `call.table("<name>")` is a dict kept between calls, `call.save()` writes it.
- Plugins live in `src/labkit/`, one module each.
