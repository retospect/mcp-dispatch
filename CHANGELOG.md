# Changelog

## 1.3.0 (29 Dec 2026)

- Route bare handle and URI reads through registered get actions, including mixed lists, with visibility scoping before routing and custom read-tool support. Resolve canonical paths before policy checks and share visited neighbors within the authorized request.
- Share the batch display budget across batch replies, report `truncated` per rendered item, and flag incomplete single or batch reads.
- Add `MountOptions`, `Dispatch.mount_with`, and `Dispatch.server_with` with per-tool metadata (`tool_meta`), event-loop async `Host` support, call middleware (`wrap_call`), concurrency caps (`max_concurrent_batches`), fast-reply deadlines (`deadline_s`, `on_deadline`), `write_batch` policy (`atomic` / `independent`), `single_text`, `direct_call_result`, and extra `Outcome.content` blocks.
- Move `fastembed` to the optional `meaning` extra, add `skills.configure_meaning` / `skills.reset_meaning`, and export `local_host`, `render`, and `MountOptions` at the package root alongside `Registry.availability`, `Registry.help_limit`, and non-searchable package refusals.
- Align write-batch tool descriptions and help with preflight/stop-on-failure semantics, unify error and help follow-up prefixes on `next:`, fix `Scope` false-positive redaction on non-action slash paths, and close typed-request coercion/schema parity gaps.
- Harden `toon` (sequence inputs, leading quotes, 1-column empty rows, custom separators, public `encode_cell`), `lenient` (reject `NaN`/`Infinity`/leading zeros, surrogate pairs, depth bounds), and `calltext` (depth bounds).
- Expand `mcp_dispatch.check` with scoped checks, `TypedAction` example enforcement, `run_examples`, `assert_host_contract`, and `check_skill_retrieval`; add editable `.dist-info` staging in `standard`, shared-repo release history checks, editable `guide` support, `--request-host` in CLI, non-Claude `trials.Runner`, and `mcp_dispatch.capabilities`.
- Preserve single-worker thread affinity for synchronous hosts, propagate cancellation and deadline timeouts without dropping committed receipts, and separate the `cli`, `formats`, `index`, and `capabilities` standard units.

## 1.2.0 (19 Dec 2026)

- **`mcp_dispatch.toon`** (standard library only): flat homogeneous-rows TOON serialiser and deserialiser (`dump`, `load`, `escape_cell`, `unescape_cell`) with braced `{...}` headers, visible cell-breaker escapes, and best-effort round-tripping. Exported at the package root alongside `calltext`.
- Harden first-entry standard recovery: resolve imports consistently, prove parent bindings across full local import chains, and withhold entry credit for ambiguous or indirect re-exports.

## 1.1.1 (14 Dec 2026)

- Compare pre-standard release tags whose package initializer contains only a docstring and a literal version assignment. New packages still need explicit exports.
- The package guide and generated agent instructions direct readers to package metadata and the lockfile for version information.

## 1.1.0 (14 Dec 2026)

- Plugins can declare read-only defaults with `PackageFiles`. Browse and read them through `Registry.files` or the optional `package-file/get` action. The existing skill loader shares safe file access.
- Hosts can publish selected text to their own index and return scoped `package-file` results through ordinary search. A Postgres example demonstrates version checks, stable link targets and withdrawal.
- Use a 48-hour cooldown for third-party uploads in this project's uv configuration, generated projects, trial environments and standalone CI wheel checks. The package guide explains how to adopt the same policy and test a verified first-party wheel immediately.
- Keep trial results out of source archives. The archive still includes the trial guide, project template and reference answer needed by the tests.

## 1.0.0 (14 Dec 2026)

- Actions and searches can accept one typed request. Callers still send flat keys. A request-scoped host authorizes the prepared batch and confirms each write with a receipt.
- CLI and MCP share ordered outcomes and retry guidance. See [the upgrade instructions](docs/upgrading.md) for the new host callbacks, immutable inputs and trial settings.
- The developer extra supplies package checks, installed scenarios and a wheel containing the searchable rule catalogue. Start with `mcp-dispatch guide package`.
- `mcp_dispatch.tooling` exposes the CLI's guide lookup, project initialization and package checks. The command names and options stay the same.

## 0.3.2 (4 Dec 2026)

A call as text, written and read in one place. No message or page of help changes.

- **`mcp_dispatch.calltext`** (standard library only): `render(tool, arguments)` writes `<tool> <one JSON object>`; `parse(text, tools=...)` reads a text that is exactly one call and refuses anything after it; `find(text, tools=..., skip_broken=False)` yields every call in a longer text as `Found(tool, arguments, start, end)`, where `text[start:end]` is the call. A host that carried its own copies of this form can call them. `STANDARD_NAMES` is defined there and still importable from `mcp_dispatch.skills`.
- The library writes every call it shows (hints, help, the check's messages) with `render`, and `skills.example_calls` reads with the same code. The text of every message is as it was.
- **One narrowing.** A tool's name that ends a longer word or path (`shelf/get {`, `read-get {`, `a.get {`) was found as an example call and is not any more. Text inside the arguments of a call that was found (`"text": "get {...}"`) is no longer searched for an example of its own; it was taken for one.

## 0.3.1 (3 Dec 2026)

Two options for a host; nothing changes for a host that does not use them.

- **A host can own the name `skill`.** `Registry(builtin_skills=False)` and `Dispatch(builtin_skills=False)` leave the library's own guide package out, so a plugin of the host's may be called `skill`. It is then listed in help, takes `t=skill` searches and is checked like every other package. `check.integrity` takes the same argument.
- **A host can set its own limit for the length of a docstring** in the check: `doc_limit` on `Registry`, `Dispatch` and `check.integrity`. Left out, it is `check.MAX_DOC` as before.

## 0.3.0 (3 Dec 2026)

One source for each fact (`docs/services.md`, part 8). This release breaks what 0.2 published.

- **An action can be a plain function.** A plugin class names modules, `modules = (handlers,)`, and every tagged function those modules define is an action. The registry holds the function itself, so a test that calls it runs what the dispatcher runs. Methods of the class are actions as before.
- **What stands before the `*` of an action is the host's, handed over by name.** A parameter called `call` gets the call itself, any other gets what the call holds under that name: `def put(call, *, text)`, `def put(conn, viewer, *, text)` and `def now(*, zone)` are one form. A test calls a function with just what it lists. A call that does not hold a name answers `[error:Unavailable] <path> was written for another server`. An argument written before the `*` and described in the docstring stops the registration; it used to register.
- **An action is looked up where it is defined at each call**, in its module or on its plugin, so a test that replaces a function there replaces the action.
- **A package's tests run every call that is shown to an assistant once**: `check.run_problems(dispatch, make)` and `integrity(..., call=make)` run the example of each action and each call a skill names, with what the test hands over. A call that its action refuses has reached its function; one that does not get there, or raises, is a problem.
- **Nothing is generated.** A host reads a plugin's skills from the skill files. Gone: `skills/index.json`, `mcp-dispatch update`, `skills_from` of `Registry`, `Dispatch` and `build_registry`, `check.update`. Delete the `index.json` files; nothing reads them.
- **Nothing is pinned.** Gone: `Registry.contract()`, `--contract`, and `contract` under `[tool.mcp-dispatch]`, which the command line refuses with what to do. What is lost: a default or a type that changes and that no test asserts.
- **A plugin is loaded when it is first used.** `find_plugins()` takes note of the entry points and loads nothing. A call or help for a path loads that package; `?`, a search, the skills and any page of help load them all, once.
- **A plugin that cannot be loaded no longer stops the host.** Calls for its paths answer `[error:Unavailable]`, the log has the reason, `Registry.unavailable` keeps it, and `mcp-dispatch check` returns 1 for it. Run the check when a host is deployed. `PluginError` is now raised only for what the entry points alone show: a name that is no package's name, one name for two plugins.
- **A skill file that cannot be read** is left out by a running host with a line in the log, and is a problem of the check.
- **The check walks as an assistant does**: `?`, the search, each package, each action, each argument, with every page of help made. `check.integrity({"shelf": Shelf})` is the same check for a package's own tests, with no host and nothing installed. `problems(dispatch, texts=...)` also checks the calls a host names in texts of its own.
- **The search for guides goes through a store in memory** (`mcp_dispatch.index`, `Registry.index`): `put`, `remove` and `search` over things of any kind, each with several pieces, by meaning or by words. The guides are its first kind (`docs/services.md`, part 5, the first step). Every answer of a search is as it was. A piece is embedded once, and again only when its text changes; a guide added later no longer has every guide embedded again. Gone, and never part of what a plugin imports: `skills.fits`, `_skill_meaning.SkillVectors`.
- **Fixed:** an argument whose type has no JSON schema (a `Callable`) registered, and help for its action then raised. It now stops the registration and is named.
- Not tried with assistants yet: the `Unavailable` refusal and the sentences of both guides that changed (`AGENTS.md`, "Known and open").

## 0.2.0 (29 Nov 2026)

How-to guides are found by meaning, and `help` prints tables for a person.

- **fastembed is a dependency.** An install grows by 27 packages and about 148 MB; the model, `BAAI/bge-base-en-v1.5`, is about 219 MB and is loaded at the first search that needs it. Import, start, `check`, `update`, `help` and `guide` load nothing. The model files are looked for under `FASTEMBED_CACHE_PATH`, else `mcp-dispatch/fastembed` under `XDG_CACHE_HOME` or `~/.cache`. A host that wants none of it passes `skill_search="words"` to `Dispatch` or `Registry` and gets the matching of 0.1.
- **A search for guides** (`"t": "skill"`, and any search where the guides alone answer) ranks them by how close a guide's title, summary or one of its `answers` is to what was asked. Guides that are not close are left out; when none is, the answer is "No skill matches", as before. `best_skills` ranks the same way.
- **A search that names no kind** names a guide beside the other packages' answers only when it is close, within reach of the closest, and the search has two words that are not stop words; three guides at most. The rule of 0.1, two shared words, is gone.
- **When the model cannot be loaded** the search matches by words and says so in one line; it tries again after a minute.
- The numbers behind the two bars, and what they were measured on, are in `_skill_meaning.py` and `tests/test_skill_relevance.py`. They were set on one set of 13 guides.
- **`mcp-dispatch help` prints tables** at the width of the terminal. `mcp-dispatch help --exact <path>` prints what an assistant gets for `"<path>?"`, character for character what `help` printed in 0.1. The plugin guide says `help --exact`.
- A plugin that asks for `mcp-dispatch>=0.1.1,<0.2` does not get this release. Nothing a plugin imports changed.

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
