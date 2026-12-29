# AGENTS.md: mcp-dispatch

A small framework for MCP servers used by language models: a few tools, paths behind them, plugins that publish actions and skills. Assistants write against it; people read the README.

If you are here to BUILD ON the library (write a plugin, set up a host), you do not need this file: run `uv run mcp-dispatch guide` in your own project. This file is for work ON the library.

## Set up, test

Read versions and requirements from `pyproject.toml` or the project's requirements files, and resolved versions from `uv.lock`. Keep version numbers out of prose.

Keep the 48-hour cooldown for third-party uploads in `[tool.uv]`. Review lock changes before installing. Use `--exclude-newer P2D` for standalone uv commands. Test this checkout or its freshly built wheel immediately. For another first-party wheel verify the exact file against its independent release digest before using it early. Keep the cooldown for its dependencies.

```
uv sync --locked --extra dev
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy
uv run --no-editable --locked mcp-dispatch guide          # the guide a plugin author reads
uv run --no-editable --locked mcp-dispatch guide host     # the guide for a host
uv run --no-editable --locked mcp-dispatch guide testing
uv run --no-editable --locked mcp-dispatch check package
```

For a quick local pass, use `uv run --locked pytest -q -m "not contract"`. This includes the static standard check. The full suite also exercises subprocesses and the real search model. Run it before submitting changes. Ranking and calibration share model results only for identical input batches in the same fixture.

## Layout

```
src/mcp_dispatch/
  tags.py        public imports for plugin authors
  errors.py      DispatchError and how it reads to the caller; PluginError, an entry point that cannot be taken
  registry.py    Registry: the tools, the packages, resolve(tool, arguments) -> Help | Bound, argument checks from type hints, the search, help; a plugin found through its entry point is loaded at its first use
  _registration.py   entry point discovery, deferred loading and registration checks
  skills.py      skill files (header, body), read when a package is registered; the guides as a kind of the store in memory and the bars a guide has to clear; the built-in package `skill`
  index.py       the one search's store in memory: MemoryIndex with put, remove, search over things of any kind and their pieces, by meaning or by words; `Registry.index`
  _skill_meaning.py   the model, which the process owns, and the bars measured for it
  docs.py        Google docstrings read into their parts
  calltext.py    a call as text, `<tool> <one JSON object>`: render, a strict parse of one call, find every call in a text with its span; the one place the form is written and read
  toon.py        TOON tabular serialiser and deserialiser (`dump`, `load`, `escape_cell`, `unescape_cell`) for flat homogeneous records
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
- **Core has one dependency**, pydantic. `fastembed` (`meaning` extra) is optional and imported inside the model loader (defaulting to word search when absent). `mcp` is an extra; import it inside the functions that need it.
- The library knows nothing of a host's storage, identity or transactions: what an action gets as `call` is the host's and is passed through untouched.
- Code style: ruff (line length 88) and mypy clean. Test names are sentences that say what holds.
- Do not push, tag or change `.github/workflows/workflow.yml` (PyPI trusted publishing is bound to that file name) unless asked.

## Working on 1.0

Read `docs/upgrading.md` before changing the host or call contract. The CLI and MCP share batch preflight and ordered outcomes. Preserve receipts across failures and judge results by status. Keep the standard and its development dependencies out of runtime imports. Keep generated catalogues, inventories and reports out of Git.

The CLI in the dispatch unit uses `mcp_dispatch.tooling` and supplies the default plugin group. Tooling loads `mcp_dispatch.standard` only for measured checks. Each has its own source and test ownership in `pyproject.toml`. Trials remain independent. They all ship in one wheel.

## SE companion change, 24 December 2026

Branch `topic/me8893523-batch` is based on Melchior's `feat/unified-get`
at `733b7ef04e78d5048cdc79c165322f495e6fd5bf`. It shares the existing
display budget among batch replies and identifies truncated reads. Long
replies can still need projection or pagination. Write receipts keep
their original retry policy. There are no settings, migrations or secrets.
Run the checks above and compare with the base using
`mcp-dispatch check package --base 733b7ef04e78d5048cdc79c165322f495e6fd5bf`
with `FASTEMBED_CACHE_PATH` pointing to the existing local skill model
and the checker installed non-editably. All 1,680 tests, Ruff, mypy
and the package check with nine scenarios passed on this branch.
The framework maintainer owns integration. SE and PCB also run on the
unmodified base. See the private handoff for package commits. No open
decision for Reto on this topic.

## Earlier design work

See `docs/services.md` for the service proposal and the Git history of `AGENTS.md` for earlier porting notes. Verify limitations against current code and tests.

## Release history review, 24 December 2026 UTC

The `topic/catpath-release-history` branch is a tooling companion for CATPATH in the `catpath` repository. The viewer lives in `viewer/` and shares the engine's Git history. Its release preparation commit is `de609e4c53db917b3c47756e6377db71e06765f5`. The Dispatch base is `feat/unified-get` at `733b7ef04e78d5048cdc79c165322f495e6fd5bf`.

Run the setup and checks above with the search model cached. For the package comparison, add `--base 733b7ef04e78d5048cdc79c165322f495e6fd5bf`. The built wheel passed all 1,693 tests and nine package scenarios. Ruff, formatting and mypy passed. The focused Git cases are in `tests/test_standard_inputs.py`.

The checker excludes a tag only if a different distribution uniquely owns the version in the tagged tree. The report lists each excluded tag examined before choosing a predecessor. Ambiguous ownership keeps the existing comparison and records `uncertain_tag`. Dynamic metadata, moved projects and shared versions can still require manual review. A first release needs an independent worker decision.

This topic awaits framework review. It adds no runtime dependency, setting, role, secret or migration. Do not publish a second wheel under the existing distribution version. The framework owner chooses the release version and promotes the checker. No further decision is needed from Reto on the CATPATH first-release status.
