# AGENTS.md: mcp-dispatch

A small framework for MCP servers used by language models: a few tools, paths behind them, plugins that publish actions and skills. Assistants write against it; people read the README.

If you are here to BUILD ON the library (write a plugin, set up a host), you do not need this file: run `uv run mcp-dispatch guide` in your own project. This file is for work ON the library.

## Set up, test

```
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run mcp-dispatch guide          # the guide a plugin author reads
uv run mcp-dispatch guide host     # the guide for a host
```

## Layout

```
src/mcp_dispatch/
  tags.py        Plugin, @action, @searches, Tool, standard_tools: what a plugin author imports; no dependencies
  errors.py      DispatchError and how it reads to the caller; PluginError, a plugin that cannot be loaded
  registry.py    Registry: the tools, the packages, resolve(tool, arguments) -> Help | Bound, argument checks from type hints, the search, help, contract()
  skills.py      skill files (header, body), the generated index, the search over skills, the built-in package `skill`
  docs.py        Google docstrings read into their parts
  lenient.py     JSON sent as text, read with repairs
  dispatch.py    Dispatch: a host in a few lines (tools, plugins, the initial message, the server)
  mcp_tools.py   the tools as an MCP server shows them (`register` and the annotations need the extra `mcp`; the schemas do not)
  check.py       problems(dispatch), update(dispatch): what `mcp-dispatch check` and `update` do
  command.py     a call made without a client: the words of a command line as arguments, `answer(registry, tool, arguments, run)`
  cli.py         the command line: guide, check, update, help, call
  trials.py      run_session: one headless assistant session with the tools it is given, its transcript read into calls and counts; what a project's trial kit builds on
  agent_instructions/   plugin.md, host.md: the guides, shipped in the wheel and printed by `mcp-dispatch guide`
tests/
trials/          the library's own kit: trials of its guides with assistants that have never seen it (trials/README.md)
```

## Rules

- **One way to do a thing.** No aliases for arguments, no second form of a call. A wrong form is refused with the right one in the hint.
- **Fail loudly at the start.** A plugin that cannot be loaded, a tag for a tool the host does not have, a skill index that does not list the files that are there: each stops the host. Nothing is logged and skipped.
- **The texts are the interface.** The guides, the tools' default descriptions, the help that `registry.py` prints, every error message and hint are read by an assistant that acts on them. A change to one is tried with fresh assistants before it is merged (`trials/README.md`), and judged against the text it replaces in the same batch.
- **An error says what to do.** Every problem the check prints names the place and the change. Every `DispatchError` that can name the right call does.
- **Core has one dependency**, pydantic. `mcp` is an extra; import it inside the functions that need it.
- The library knows nothing of a host's storage, identity or transactions: what an action gets as `call` is the host's and is passed through untouched.
- Code style: ruff (line length 88) and mypy clean. Test names are sentences that say what holds.
- Do not push, tag or change `.github/workflows/workflow.yml` (PyPI trusted publishing is bound to that file name) unless asked.

## Not built

A result object (text, tables, hints, what to store); storing what an action returns; one ranked list across packages in a search without `t` (packages answer one after the other, and a guide is named only when it shares two words with what was asked); skill search by meaning (a host's embedder); plugin tables and migrations; a contract version a plugin states; in the trial runner, a mock server made from a registry (a session can be ended after its first answered call, against a real server) and clients other than Claude Code.

## Known and open

Found by the passes that wrote the tests (28 Nov 2026) and left as they are; none is pinned by a test as wanted behaviour.

- Over MCP an answer `[error:Code] ...` has `isError: false`: a client cannot tell a refusal from an answer. Reticula's trialled texts were measured that way; changing it is a trial of its own.
- The glue in `mcp_tools.register` reaches into a private part of the SDK (`mcp._tool_manager._tools`, a subclass of its `Tool`). Not checked against `mcp` 2.x.
- A skill's header is read by a small parser, not YAML: `title: x # note` keeps the comment, and `[a, 'b, c']` splits inside the quotes.
- An `Example:` written as a list of one call (`{"calls": [{...}]}`) passes the check and is printed in help that way.
- The skill search with `limit` 0 or below returns one guide; `best_skills(limit=0)` returns none.
- `Dispatch.first_read` sizes each schema without the example path a host may give `server`, so it is a few characters low.
- The guide says an action's arguments are keyword-only; `def go(self, call, thing: str)` registers all the same.
- A `Note:` alone on its line above `Args:` takes the paragraphs after it out of help, up to the next section. The check names the section, so the author is told.
- The bar for a guide in a search that names no kind (two shared words, three guides at most) is a guess: it was set so that a search for notes does not bring a guide for every common word, and has been through no trial of its own.
- A session of the trial runner leaves the client's own copy of the conversation under `~/.claude/projects/`, one directory per working directory of a run.
- Tried by a host and not here: Reticula's trial kit (its `trials/`) ran 1,482 scenario runs over this library on 29 Nov 2026. What it found about the library's own texts: a tool called `search` draws the first call (the host guide now says so), and how-to guides are read far more often as skills than they were as notes of the host.
- Not tried with assistants (`trials/README.md`): the host guide; the check's message for an example that is not JSON, which no run of round one came to see; every message added on 28 Nov 2026 by the two test passes; `mcp-dispatch call`.
