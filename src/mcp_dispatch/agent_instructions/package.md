# Start a Python distribution

Run `mcp-dispatch guide package` from the installed wheel before creating a repository. The guides and rules work offline. For an existing distribution, run `mcp-dispatch init --existing` in its root. Review the proposed edits, make any needed changes by hand, then rerun the command.

## Start in a new directory

```sh
mcp-dispatch init stock-room
cd stock-room
```

The distribution is named `stock-room`. Its Python import is `stock_room`. A plugin registration such as `shelf` names a group of action paths and can differ from both. A plain library needs no plugin or host.

Initialization creates missing files and leaves existing files intact. If it reports a conflict, review every listed path before retrying. It never installs dependencies, initializes Git, commits changes, registers a plugin or publishes anything.

## Make the first check reproducible

1. Select the intended Git worktree. Run `git rev-parse --show-toplevel` to check its root. If starting a separate repository from scratch, run `git init` in the new directory.
2. Write the owner's chosen licence to `LICENSE`. Review the project description and local instructions in `AGENTS.md`.
3. Run `uv lock` and `uv sync --locked` with the approved package sources. Use `--offline` when all dependencies are cached. Keep the development requirement `mcp-dispatch[dev]` and any runtime dependency in the same lock. Commit `uv.lock`.
4. Run `uv run mcp-dispatch check package`. For later changes include `--base REV` with the actual comparison revision. A check can name a rule such as `size.function`. Run `uv run mcp-dispatch guide rule size.function` to see the requirement, rationale and enforcing check.

Commit the source declarations, tests and intentional fixtures. Do not commit generated catalogues, inventories or reports.

## Choose a guide

- Expose an action with `uv run mcp-dispatch guide plugin`.
- Mount plugins with `uv run mcp-dispatch guide host`.
- Plan a change with `uv run mcp-dispatch guide spec`.
- Check a release with `uv run mcp-dispatch guide testing`.
