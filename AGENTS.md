# AGENTS.md: mcp-dispatch

A small framework for MCP servers used by language models: a few tools, paths behind them, plugins that publish actions and skills. Assistants write against it; people read the README.

If you are here to BUILD ON the library (write a plugin, set up a host), you do not need this file: run `uv run mcp-dispatch guide` in your own project. This file is for work ON the library.

## Set up, test

Keep the 48-hour cooldown for third-party uploads in `[tool.uv]`. Review lock changes before installing. Use `--exclude-newer P2D` for standalone uv commands. Test this checkout or its freshly built wheel immediately. For another first-party wheel verify the exact file against its independent release digest before using it early. Keep the cooldown for its dependencies.

```
uv sync --locked --extra dev
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run mcp-dispatch guide          # the guide a plugin author reads
uv run mcp-dispatch guide host     # the guide for a host
uv run mcp-dispatch guide testing
uv run mcp-dispatch check package
```

For a quick local pass, use `uv run --locked pytest -q -m "not contract"`. This includes the static standard check. The full suite also exercises subprocesses and the real search model. Run it before submitting changes. Ranking and calibration share model results only for identical input batches in the same fixture.

## Layout

```
src/mcp_dispatch/
  tags.py        Plugin (and its `modules`), @action, @searches, Tool, standard_tools: what a plugin author imports; no dependencies
  errors.py      DispatchError and how it reads to the caller; PluginError, an entry point that cannot be taken
  registry.py    Registry: the tools, the packages, resolve(tool, arguments) -> Help | Bound, argument checks from type hints, the search, help; a plugin found through its entry point is loaded at its first use
  _registration.py   entry point discovery, deferred loading and registration checks
  skills.py      skill files (header, body), read when a package is registered; the guides as a kind of the store in memory and the bars a guide has to clear; the built-in package `skill`
  index.py       the one search's store in memory: MemoryIndex with put, remove, search over things of any kind and their pieces, by meaning or by words; `Registry.index`
  _skill_meaning.py   the model, which the process owns, and the bars measured for it
  docs.py        Google docstrings read into their parts
  calltext.py    a call as text, `<tool> <one JSON object>`: render, a strict parse of one call, find every call in a text with its span; the one place the form is written and read
  lenient.py     JSON sent as text, read with repairs
  dispatch.py    Dispatch: a host in a few lines (tools, plugins, the initial message, the server)
  mcp_tools.py   the tools as an MCP server shows them (`register` and the annotations need the extra `mcp`; the schemas do not)
  check.py       problems(dispatch), what `mcp-dispatch check` does: every action and skill, and a walk through every page of help; integrity(plugins), the same for a package's own tests; run_problems, every call that is shown to an assistant run once with what a test hands over
  command.py     a call made without a client: the words of a command line as arguments, `answer(registry, tool, arguments, run)`
  _reflection.py, _binding.py   typed requests, presence and captured invocations
  _execution.py, _scope.py      Host, Outcome, batch preflight and scoped discovery
  _scenarios.py, _workflows.py  isolated cases and observation in the measured test run
  _action_checks.py   argument documentation and example validation
  standard/      package rules, comparison and measurement
  cli.py         guide, init, check, help and call
  tooling.py     public interface for guide lookup, project initialization and package checks
  _review.py     package and release evidence
  trials.py      run_session: one headless assistant session with the tools it is given, its transcript read into calls and counts; what a project's trial kit builds on
  agent_instructions/   package, plugin, host, spec and testing guides
tests/
trials/          the library's own kit: trials of its guides with assistants that have never seen it (trials/README.md)
```

## Rules

- **One way to do a thing.** No aliases for arguments, no second form of a call. A wrong form is refused with the right one in the hint.
- **One source for each fact.** What an assistant is told about an action is read from the function: its tag, signature, type hints and docstring. Nothing is generated from them and nothing is pinned in a file; a copy would need a test that keeps it in step (`docs/services.md`, part 8).
- **Found when the host is deployed, not when it is loaded.** A plugin is loaded when it is first used. One that cannot be loaded, or is tagged for a tool the host does not have, answers `Unavailable` and is logged; a skill file that cannot be read is left out and logged. Neither stops the host. `mcp-dispatch check` loads every plugin and returns 1 for each: a host runs it when it is deployed, and a package's own tests run `check.integrity`. What is known without loading a plugin still stops the start: a name that is no package's name, one name for two plugins, a host without a tool that only reads.
- **The texts are the interface.** The guides, the tools' default descriptions, the help that `registry.py` prints, every error message and hint are read by an assistant that acts on them. A change to one is tried with fresh assistants before it is merged (`trials/README.md`), and judged against the text it replaces in the same batch.
- **An error says what to do.** Every problem the check prints names the place and the change. Every `DispatchError` that can name the right call does.
- **Core has two dependencies**, pydantic and fastembed. Import fastembed inside the model loader. `mcp` is an extra; import it inside the functions that need it.
- The library knows nothing of a host's storage, identity or transactions: what an action gets as `call` is the host's and is passed through untouched.
- Code style: ruff (line length 88) and mypy clean. Test names are sentences that say what holds.
- Do not push, tag or change `.github/workflows/workflow.yml` (PyPI trusted publishing is bound to that file name) unless asked.

## Working on 1.0

Read `docs/upgrading.md` before changing the host or call contract. The CLI and MCP share batch preflight and ordered outcomes. Preserve receipts across failures and judge results by status. Keep the standard and its development dependencies out of runtime imports. Keep generated catalogues, inventories and reports out of Git.

The CLI in the dispatch unit uses `mcp_dispatch.tooling` and supplies the default plugin group. Tooling loads `mcp_dispatch.standard` only for measured checks. Each has its own source and test ownership in `pyproject.toml`. Trials remain independent. They all ship in one wheel.

## Historical notes through 0.3.2

The remaining sections describe the earlier design and porting review. Check current code and tests before carrying an issue forward. In particular, 1.0 adds structured outcomes, scoped discovery and batch preflight.

### Not built

A result object (text, tables, hints, what to store); storing what an action returns; one ranked list across packages in a search without `t` (packages answer one after the other); plugin tables and migrations; a contract version a plugin states; in the trial runner, a mock server made from a registry (a session can be ended after its first answered call, against a real server) and clients other than Claude Code.

Specified and not built (`docs/services.md`): needs and providers, so that a plugin says what it needs and a host provides it; and the services on top, each a package of its own (one Postgres database with a schema for each module, secrets and settings, things and links, the index). It would answer points 2 and 3 below, and "one ranked list across packages" above.

Built from that specification and released as 0.3.0 from the branch `one-source`: its part 8, one source for each fact, and the first step of its part 5, the store in memory that the search for guides now goes through (`CHANGELOG.md`, 0.3.0). The store in Postgres, the handle a plugin gets and the one ranked list across packages are not built.

### What a host like precis needs that is not here

Read from the source of precis-mcp on 29 Nov 2026 (seven verbs over more than 50 kinds, more than 300 skills, plugins for handlers, job types, migrations, skills and commands) and tried against this library with a throwaway plugin. Its live server could not be reached, so nothing here was seen running there. What already carries over: an id that is a string, a number or a list of both; a dict argument, also sent as JSON text or from a shell; `dry_run` and `confirm` as plain arguments; an answer of any size.

In the order in which they would bite a port:

1. **A call by kind and id, with no path.** precis is called as `get(kind='paper', id='pa12')`, and an id's two letters can name the kind, so `get(id='pa12')` works. Here every call names `<package>/<action>`; `kinds=` on an action is shown in help and checked by nobody.
2. **One ranked search over several kinds.** precis takes `kind='paper,memory'` and `kind='*'` and merges the hits of every kind into one list. Here `t` is one kind and packages answer one after the other. Since today a `t` with a comma or `*` is refused with the calls to send; before, it went to whichever package takes any kind, as a kind of that odd name.
3. **A plugin that is installed but cannot run here.** precis leaves out a kind whose key, setting or service is missing, or whose plugin was built for another contract, and tells the assistant which kinds are missing and why. Here any plugin that cannot be loaded stops the host, which is right for a broken plugin and wrong for a paid service nobody configured. Wanted: a plugin says what it needs, and a call to it answers "not available here" with the reason.
4. **A host that only reads.** `precis serve --read-only` offers `get` and `search` alone. Here a host without `create` refuses to start with a plugin that has a `create` action. Wanted: a tool the host knows and does not offer.
5. **An answer that is not text.** precis returns plots as image blocks beside the text. Here an action that returns anything but `str` is a `TypeError` (the result object under "Not built").
6. **A refusal marked as an error.** precis answers a refused call with `isError: true` and the text; here it is text with `isError: false` (first point under "Known and open").
7. **An answer that fits.** precis cuts an answer over 24 kB at a line, adds an outline of what was cut and names the call that reads the rest. Here an action's answer goes out whole.
8. **Many skills.** `skill/list` prints every skill on one line each: fine for six, about 30 kB for the skills of precis, which is why precis stopped listing them. No tiers, no listing by package, and a long skill is returned whole.
9. **A list of calls checked before the first runs.** precis checks every item of its batch of memory searches before it runs any. Here a malformed third call is refused after the first two ran.
10. **Skills as MCP prompts and resources**, and resource templates for refs. Here the tools are the only way in.
11. **A near miss that has one reading.** precis runs `view='full'` as the view it must mean and says so in the first line. Here a value that is not one of the fixed set is refused with the set: one way to do a thing, by rule.

The host's own, with the seam in place (`run`, `bound.tool.writes`, `bound.action.path`): who is calling and what their role may write, a ledger of calls, a retry of a call that met a lock, hints that are not refusals, jobs that run after the call returns.

### Known and open

Found by the passes that wrote the tests (28 Nov 2026) and left as they are; none is pinned by a test as wanted behaviour.

- Over MCP an answer `[error:Code] ...` has `isError: false`: a client cannot tell a refusal from an answer. Reticula's trialled texts were measured that way; changing it is a trial of its own.
- The glue in `mcp_tools.register` reaches into a private part of the SDK (`mcp._tool_manager._tools`, a subclass of its `Tool`). Not checked against `mcp` 2.x.
- A skill's header is read by a small parser, not YAML: `title: x # note` keeps the comment, and `[a, 'b, c']` splits inside the quotes.
- An `Example:` written as a list of one call (`{"calls": [{...}]}`) passes the check and is printed in help that way.
- The skill search with `limit` 0 or below returns one guide; `best_skills(limit=0)` returns none.
- `Dispatch.first_read` sizes each schema without the example path a host may give `server`, so it is a few characters low.
- What stands before the `*` of an action is the host's, handed over by name; what stands after it is an argument. An argument written before the `*` stops the registration when the docstring describes it, and is taken for the host's otherwise: a run finds that (`check.run_problems`), the check does not.
- A `Note:` alone on its line above `Args:` takes the paragraphs after it out of help, up to the next section. The check names the section, so the author is told.
- The two bars of the guide search (`_skill_meaning.py`) were set on one calibration set of 13 guides, 156 paraphrases and 40 unrelated searches, and tried on no other. A search for guides is answered by the guides above .47: the right one for 154 of 156 paraphrases, and 6 of 31 unrelated searches get guides where "No skill matches" was due. Beside other packages a guide is named above .62 and within .10 of the best, and only for a search of two words that are not stop words: the right one for 88 of 156, and for no unrelated search. A host with many guides, or guides that are much alike, may need other numbers.
- A session of the trial runner leaves the client's own copy of the conversation under `~/.claude/projects/`, one directory per working directory of a run.
- Tried by a host and not here: Reticula's trial kit (its `trials/`) ran 1,530 scenario runs over this library on 29 Nov 2026. What it found about the library's own texts: a tool called `search` draws the first call (the host guide now says so), and how-to guides are read far more often as skills than they were as notes of the host.
- Not tried with assistants (`trials/README.md`): the host guide; the check's message for an example that is not JSON, which no run of round one came to see; every message added on 28 Nov 2026 by the two test passes; `mcp-dispatch call`.
- Not tried with assistants, from the branch `one-source` (1 Dec 2026): the refusal `[error:Unavailable] <package> cannot be loaded on this server` and its hint; the refusal `[error:Unavailable] <path> was written for another server: it needs <name>, which a call here does not have`; in the plugin guide, that nothing is generated from a skill file, the commands of section 5 without `update`, and what a tag for a missing tool does; in the host guide, when a plugin is loaded and what the check is for; the message for a `contract` that is still named in `[tool.mcp-dispatch]`. From 0.3.2: the section "A call as text" of the host guide, and the messages of `calltext.parse` (a text that is not one call, text after a call), which no run has come to see. The plugin guide does not yet say that an action can be a plain function of a module (`Plugin.modules`), nor that what stands before its `*` is handed over by name, nor that a package's tests run every shown call once: whether the method form stays beside the function is open (`docs/services.md`, point 13).
- The store in memory (`index.py`) is the registry's and no guide names it. Taken by the builder and not ruled (`docs/services.md`, part 5, "Built"): piece 0 of a thing is its title and piece 1 the line a hit shows; the bar below which a match is noise is the store's, the .47 measured on guides, for every kind; a plugin can reach the store as `self.registry.index`, and nothing stops it from putting a person's text there (point 17). A search holds the store's lock while the model works, so a second search of that host waits for it.
- Over MCP a call is resolved on the event loop, so the first use of a plugin that is slow to import holds the server's other calls for as long as the import takes, once.
- A page of help names the skills that use an action and the kinds every package finds, so asking for any page loads every plugin. Only a call for a path loads one plugin alone. A search loads them all until there is a store that answers it (`docs/services.md`, part 5).
