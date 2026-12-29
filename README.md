# mcp-dispatch

A small framework for MCP servers whose tools are used by language models.

An MCP server usually shows an assistant one tool per thing it can do. Every tool's name, description and schema is read in every conversation, so a server that can do much costs much before the first call, and a permission has to be given tool by tool.

mcp-dispatch shows five tools and keeps everything else behind them:

| Tool | What it is for |
|---|---|
| `get` | reads |
| `search` | finds things, and the how-to guides |
| `create` | adds or changes |
| `destroy` | removes for good |
| `share` | gives someone access |

A call names a path and its arguments: `create {"path": "shelf/add", "title": "Dune"}`. The paths come from plugins: Python classes whose tagged methods are the actions. What the assistant needs to know about an action is made from its signature and docstring and is fetched when it is needed (`"shelf/add?"`), as are the how-to guides a plugin ships (`search {"q": "lend a book", "t": "skill"}`).

What you get:

- **A small first read.** Five tool descriptions and a short first message, however many actions are installed.
- **One switch per risk.** A client that lets an assistant read without asking, and asks before it deletes or shares, needs four settings.
- **Guide search.** Describe a task in your own words to find guides by words out of the box, or by semantic meaning when the optional `mcp-dispatch[meaning]` extra (`fastembed`) is installed.
- **Plugins.** A package adds its actions by listing one class under an entry point. The host finds it when it starts.
- **A command line that falls out of it.** `mcp-dispatch call create shelf/add title=Dune` makes the same call without a client, and `mcp-dispatch help --exact shelf/add` prints what an assistant would read about it.
- **Interface text that is checked.** `mcp-dispatch check` fails when an action is not documented in full, when an example call is not one the action accepts, or when a how-to guide names a call that no longer exists.
- **Interface text that can be tried.** `mcp_dispatch.trials` runs an assistant that has never seen your server against it, with your tools and nothing else, and keeps what it called. A text an assistant acts on is judged by what assistants do with it, beside the text it replaces.

## Who writes against it

Assistants do. The guide is written for them and ships in the package:

```
uv run mcp-dispatch guide          # how to write a plugin
uv run mcp-dispatch guide host     # how to set up a host
```

This project and new `mcp-dispatch init` projects use a 48-hour cooldown for third-party uploads. For an existing uv project, set `exclude-newer = "P2D"` under `[tool.uv]` at the workspace root. Review the updated lock before syncing. If `python -m pip install --help` lists `--uploaded-prior-to`, use `python -m pip install --uploaded-prior-to P2D mcp-dispatch`. An installer decides which files it accepts. Installing this library leaves the machine's settings alone.

New projects get an `AGENTS.md` from the package initializer. For an existing plugin project, add these instructions to `AGENTS.md` after installing the development extra.

```
Read `uv run mcp-dispatch guide package` for the standard and `uv run mcp-dispatch guide` before changing a plugin.

Wait at least 48 hours for third-party uploads and review lock changes before syncing.
Read `uv run mcp-dispatch guide testing` for the test helpers and installed scenarios.
Run `uv run mcp-dispatch check` and `uv run mcp-dispatch check package` before submitting changes.
```

## A host in a few lines

```python
from mcp_dispatch import SKILL_SEARCH, Dispatch

dispatch = Dispatch()                  # the standard tools and the search
dispatch.find_plugins()                # every plugin that is installed
dispatch.add_initial_message("You keep the lab's bookshelf for its people.")
dispatch.add_initial_message(SKILL_SEARCH)
dispatch.server("bookshelf").run()
```

Install with `pip install "mcp-dispatch[mcp]"` for a host, `pip install "mcp-dispatch[mcp,meaning]"` for semantic skill search, or `pip install mcp-dispatch` for a plugin.

## Run a one-off function or submit it to a host

Declare a synchronous function in a module such as `tasks.py`. Give it one
positional argument and return a JSON object.

```python
from mcp_dispatch.capabilities import capability

@capability("books.count")
def count(payload: dict) -> dict:
    return {"count": len(payload["titles"])}
```

The host chooses which modules to inspect. Discovery reads their own
declarations, skips imports and rejects duplicate names.

```python
import tasks
from mcp_dispatch.capabilities import discover

task = discover(tasks)["books.count"]
payload = {"titles": ["Dune"]}
assert task.run(payload) == {"count": 1}

# The host supplies submit(name, payload) and returns a JSON receipt.
receipt = task.send(payload, submit)
```

Both paths copy the payload and reply through UTF-8 JSON. Use dictionaries
with string keys, lists, strings, finite numbers, booleans and `None`.
Invalid inputs fail before the call. A bad receipt can arrive after the host
has accepted work, so check the job before retrying. The host owns
authorization, scheduling and storage. The library never retries a call.

## Package defaults

Plugins can ship templates and reference text in a read-only directory. An opted-in host exposes `get {"path":"package-file/get"}` to list them. Give `id` a package to narrow the list or a full name such as `almanac/templates/calendar.json` to open a file.

An author can select UTF-8 files for a host's shared index. With a search provider installed, `search {"q":"solstice"}` finds published text alongside other results. The [Postgres host example](examples/pg_host) shows how to publish, update and withdraw files while preserving incoming links.

## Batches and scoped hosts

Use `Dispatch.execute(tool, arguments, host=host)` to submit a call or a list under `calls`. The host checks the entire batch before work starts. A later write can still fail after an earlier one committed. Read each `Outcome.status` and keep any receipts. See [Upgrading](docs/upgrading.md) for request factories and retry handling.

## Developing a package

Add `mcp-dispatch[dev]` to the project's locked development dependencies. Start with `mcp-dispatch guide package`. Run `mcp-dispatch guide testing` for installed workflows and `mcp-dispatch check package` for a local JSON report. Keep generated catalogues, inventories and reports out of Git.

## Origins

mcp-dispatch began inside [Reticula](https://github.com/retospect/reticula-mcp). See `trials/README.md` for the assistant trials.

## Licence

MIT, see `LICENSE`. A plugin or a host that builds on mcp-dispatch may carry any licence.
