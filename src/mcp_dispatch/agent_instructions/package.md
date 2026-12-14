# Start a Python distribution

Run `mcp-dispatch guide package` from the installed wheel before creating a repository. The guides and rules work offline. For an existing distribution, run `mcp-dispatch init --existing` in its root. Review the proposed edits, make any needed changes by hand, then rerun the command.

## Start in a new directory

```sh
mcp-dispatch init stock-room
cd stock-room
```

The distribution is named `stock-room`. Its Python import is `stock_room`. A plugin registration such as `shelf` names a group of action paths and can differ from both. A plain library needs no plugin or host.

Initialization creates missing files and leaves existing files intact. If it reports a conflict, review every listed path before retrying. It never installs dependencies, initializes Git, commits changes, registers a plugin or publishes anything.

## Keep version numbers out of prose

Read the distribution version, supported Python and dependency ranges from `pyproject.toml` or the requirements file that declares them. Check `uv.lock` for the resolution and `importlib.metadata.version(name)` for the installed version.

Point readers to those sources in READMEs, guides, docstrings and agent instructions. Do not copy numbers into prose or write tests that require those copies. Generate any display that needs the value from metadata. Changelog headings identify historical releases.

## Wait 48 hours for third-party uploads

When resolving dependencies, allow two days for a bad upload to be reported or withdrawn. The clock starts separately for each file on the package index. The wait covers transitive dependencies too. Review sources, versions and hashes in the lock before installing. Older files can still be unsafe.

New projects include this setting. In an existing project add the key to the workspace root's `[tool.uv]` table, or keep a longer delay.

```toml
[tool.uv]
exclude-newer = "P2D"
```

For a standalone command use `uvx --exclude-newer P2D` or `uv pip install --exclude-newer P2D`. If `python -m pip install --help` lists `--uploaded-prior-to`, use `python -m pip install --uploaded-prior-to P2D`. Keep settings local to the project or command. Libraries cannot set the policy for downstream installers.

You can test your own checkout or a wheel you built immediately. For an early first-party release, compare the exact wheel's SHA-256 with the independent release record. Use that verified local file for the specific dependency in a disposable checkout. For example, when a new dispatch wheel is still inside the waiting period, add the following with its actual path and filename.

```toml
[tool.uv.sources]
mcp-dispatch = { path = "/path/to/<verified-wheel>.whl" }
```

Keep the delay for all index dependencies. Local paths and direct references need separate review. Never exempt a package on its name alone or commit a workstation path. Discard the temporary checkout and its lock after testing.

## Make the first check reproducible

1. Select the intended Git worktree. Run `git rev-parse --show-toplevel` to check its root. If starting a separate repository from scratch, run `git init` in the new directory.
2. Write the owner's chosen licence to `LICENSE`. Review the project description and local instructions in `AGENTS.md`.
3. Run `uv lock` with the approved package sources. Review the diff, then run `uv sync --locked`. Use `--offline` when all dependencies are cached. Keep the development requirement `mcp-dispatch[dev]` and any runtime dependency in the same lock. Commit `uv.lock`.
4. Run `uv run mcp-dispatch check package`. For later changes include `--base REV` with the actual comparison revision. A check can name a rule such as `size.function`. Run `uv run mcp-dispatch guide rule size.function` to see the requirement, rationale and enforcing check.

Commit the source declarations, tests and intentional fixtures. Do not commit generated catalogues, inventories or reports.

## Choose a guide

- Expose an action with `uv run mcp-dispatch guide plugin`.
- Mount plugins with `uv run mcp-dispatch guide host`.
- Plan a change with `uv run mcp-dispatch guide spec`.
- Check a release with `uv run mcp-dispatch guide testing`.
