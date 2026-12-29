# Set up a host for mcp-dispatch

A host is the program an assistant connects to. It names the tools, finds the plugins, says what an assistant is told first, and serves. The plugins do the rest (`mcp-dispatch guide`).

```python
# src/my_package/host.py
from mcp_dispatch import SKILL_SEARCH, Dispatch


def dispatch() -> Dispatch:
    d = Dispatch()                 # the standard tools and the search
    d.find_plugins()               # every plugin installed under "mcp_dispatch.plugins"
    d.add_initial_message("You keep the lab's bookshelf for its people.")
    d.add_initial_message(SKILL_SEARCH)
    return d

```

```toml
# pyproject.toml
[project]
dependencies = ["mcp-dispatch[mcp]"]

[tool.mcp-dispatch]
host = "my_package.host:dispatch"      # so that check and help look at this host
```

A project that has no host of its own and lists its plugins under another entry point group says so in the same table: `group = "my_host.plugins"`.

## The tools

`Dispatch()` has the standard set, one tool per kind of change, so that a client's permission per tool is a switch per risk: `get` reads, `create` writes, `destroy` removes for good, `share` gives access. The `search` tool is always there and is not listed by the host.

- Your own words for a standard tool: `Dispatch(standard_tools({"get": "Read the shelf. ..."}))`. A description is read by the assistant before every first call: say what the tool is for and show one call.
- Your own words for the search: `Dispatch(search="Search the books. ...")`.
- Guide search and `best_skills` rank by words by default when `fastembed` is absent, and by meaning when the optional `mcp-dispatch[meaning]` extra (or a custom embedder configured via `skills.configure_meaning` before constructing `Dispatch` or `Registry`) is installed. Pass `skill_search="words"` to `Dispatch` or `Registry` to always match by words without loading a model.
- Your own set: `Dispatch([Tool("read", "...", writes=False), Tool("write", "...")])`. `writes=False` marks a tool that changes nothing; `destructive=True` one whose actions cannot be undone, which a client may ask the person about. One tool must only read. A plugin is written for the names of the tools: with your own set, only plugins tagged for it load.

With `mcp-dispatch[meaning]` installed, the first semantic guide search loads `BAAI/bge-base-en-v1.5` and embeds the installed headers in memory. Set `FASTEMBED_CACHE_PATH` to reuse model files, including in an image with `HF_HUB_OFFLINE=1`. The default cache is `mcp-dispatch/fastembed` under `XDG_CACHE_HOME` or `~/.cache`. If `fastembed` or the model is unavailable, the search matches by words and says so in the answer. A search for guides that none is close to answers "No skill matches"; beside the answers of other packages a guide is named only when it fits well and the search has two words or more.

## The plugins

`find_plugins()` takes note of every plugin installed under the entry point group (`Dispatch(group="my_host.plugins")` for a group of your own). `add("shelf", Shelf)` adds one class by hand. A plugin that was found is loaded when it is first used: at the first call or help for one of its paths, or when everything installed is asked for (`?`, a search, the skills). One that cannot be loaded then, or that is tagged for a tool you do not have, does not stop the host: calls for its paths are answered `[error:Unavailable]`, and the log has the reason. Run `uv run mcp-dispatch check` when you deploy the host: it loads every plugin and returns 1 when one cannot be loaded.

### Offer package files

Opt in once on the registry's read tool.

```python
from mcp_dispatch import package_file_plugin

d.add("package-file", package_file_plugin(d.registry.read_tool))
```

`get {"path":"package-file/get"}` lists names. Supply `id` with a package to narrow the list, or with an exact name to read its original text. The same action uses your host's read tool if you rename it. No storage service is needed. The built-in guide is `find-package-files`.

To add shared search, pass `find=your_provider` in that registration. The callback `find(call, *, q, names, limit)` receives a frozen set of permitted indexed names. Apply this set before ranking, counting or limiting. Return a ranked sequence of `PackageFileHit(name, sha256, excerpt)`, one per file, using the lowercase SHA-256 of the entire source. On word fallback a sequence may set `degraded = True`. The reader drops unknown names and stale digests. `search {"q":"solstice"}` includes the provider. Add `"t":"package-file"` and optionally `"package":"almanac"` to narrow it. A host that merges results itself should invoke the provider once.

Require the read tool, `package-file/get` and `owner/files/relative-name` in `visible`. Search also requires `package-file/search` on the search tool. Apply the same rules to links and every other graph route. Keep the publication connection and administrative registry out of actions.

Only an authorized host publishes `d.registry.files.snapshot(owner)`. Check the installed distribution, complete inventory and manifest digest before committing. Serialize per collection and owner. Compare numeric client release versions, reject downgrades and same-version changes, and skip identical input. Replace changed text and derived work atomically. Clear missing payloads while retaining link targets. A valid empty selection withdraws the owner's files. A failed scan leaves the previous publication intact. See `examples/pg_host` in the source repository for a Postgres implementation.

## What an assistant is told first

The initial message, the tools' descriptions and their schemas are read in every conversation, before the first call. Keep them small; `mcp-dispatch check` prints their size.

- `add_initial_message(text)` adds a part; the parts are joined in the order added. The whole has a limit of 2000 characters (`Dispatch(initial_limit=...)`).
- Say who the assistant works for, what the first call is if there is one, and how to find out more. `SKILL_SEARCH` is the line for the last: it names the search for how-to guides.
- A skill that every conversation needs: `add_initial_message(d.skill("lend-a-book"))`. One or two at most; every other skill is found when it is needed.
- What depends on who is calling (their own notes, the one or two skills that fit their role) cannot be in the initial message: a server has one. Put it in the answer of an action, and name that action in the initial message as the first call. Such an action can pick skills with `self.registry.best_skills("<what this caller does>", limit=2)`.
- If one call has to come first, say so in the search's description as well: `Dispatch(search="Search the books, after the start call has begun the conversation. ...")`, with the start call written out as your first message writes it. A tool called `search` is an obvious first call. On a host whose first message named its start call, conversations that began with one plain request began with the search in a third of the cases, and in none once the search's description said what comes before it.
- Every part here is a text an assistant acts on. Change one at a time and try the change with a real assistant before you ship it: `mcp_dispatch.trials.run_session` runs one that has your server's tools and nothing else, and reads what it called from the transcript.
- Keep the exposed MCP surface narrow and single-path: offer one clear path and argument name per operation, and when retiring or renaming an input, drop the old spelling cleanly rather than carrying deprecated aliases or custom migration shims across restarts (assistants read the current schema and help on restart).
- Keep replies within the 24 KB display budget shared across batch items: encourage plugins to paginate with explicit `limit`/`cursor` and `next: <tool> {json}` follow-ups, use `mcp_dispatch.toon.dump` for tabular results, and hand off long-running work to a background job with a status handle instead of blocking interactive calls.

## Scope each request to its caller

The application builds one `Dispatch` for its installed plugins. It supplies a fresh `Host` for each authenticated request. The factory receives the MCP context and closes over the caller. Use the same scoped host for the entire batch.

The example assumes your application supplies an account with `visible` and `authorize` methods and a transaction context. The transaction exposes the book store, rechecks permission, records whether a refusal rolled back and supplies a durable receipt after commit.

```python
from mcp_dispatch import DispatchError, Host, Outcome


def scoped(account, storage):
    def run(bound):
        write = bound.tool.writes
        tx = storage.transaction(account, writes=write)
        try:
            with tx:
                tx.authorize(bound)
                answer = bound.invoke(tx.books)
        except DispatchError as exc:
            if write and not tx.rolled_back:
                return Outcome("unknown", retry="reconcile")
            retry = "reread" if exc.code == "Conflict" else "fix"
            return Outcome("refused", exc.render(), error=exc.code, retry=retry)
        if write:
            return Outcome("committed", answer, receipt=tx.receipt)
        return Outcome("read", answer)

    return Host(account.visible, account.authorize, run)
```

`visible(tool, path)` controls discovery, including help. Every visibility check receives one of six path shapes:

| `tool` | `path` | What it governs |
|---|---|---|
| `<tool>` | `""` | Whether the caller sees `<tool>` in tool discovery and can invoke it at all |
| `<action.tool>` | `"<pkg>/<action>"` | Whether the caller can discover, read help for, or call that action |
| `<read_tool>` | `"<pkg>/<skill>"` | Whether the caller can list, search, or read that skill |
| `<read_tool>` | `"<pkg>/skills/<skill>"` | Additional disambiguating check when `<skill>` shares a name with an action in `<pkg>` |
| `"search"` | `"<pkg>/search"` | Whether `<pkg>` participates in `search` and appears in `search?` |
| `<read_tool>` | `"<pkg>/"` | Whether an unavailable/failed `<pkg>`'s error status may be disclosed |

When `package-file` is mounted, file access also checks `<read_tool>` on `"package-file/get"` and `"<owner>/files/<relative-name>"`.

`authorize(bound)` checks the normalized `bound.params` and explicitly supplied names in `bound.supplied` before any write starts. Raise `DispatchError` on refusal (with recovery calls written in `hint` so dispatch emits a consistent `next:` follow-up). Recheck mutable permissions in the transaction. The first argument of the action, `call`, is the object passed to `bound.invoke`.

Verify your host implementation in tests with `mcp_dispatch.check.assert_host_contract(dispatch, make_host)` (checks visibility non-leakage across help/errors/skills, harmless read execution, read partial failure and write batch preflight for synchronous hosts) and `mcp_dispatch.check.check_skill_retrieval(dispatch)` (checks that every skill ranks #1 for its declared `answers:`).

## Serve or mount the tools

```python
def serve(d, authenticate, storage):
    def request_host(ctx):
        return scoped(authenticate(ctx), storage)

    d.server("bookshelf", host=request_host).run()


def mount(d, mcp, authenticate, storage):
    d.mount(mcp, host=lambda ctx: scoped(authenticate(ctx), storage))
```

For direct use, `d.execute(tool, arguments, host=scoped(account, storage))` returns one ordered outcome per position. A preflight refusal leaves every other write unstarted. If execution stops, keep earlier receipts. For an unknown commit reconcile with storage before retrying. Only replay an individual effect when its provider supports a stable operation key and confirms the same input. A conflict requires rereading the target. Independent reads may continue.

### Mount options, deadlines and threading

Pass a `MountOptions` instance to `d.mount_with(mcp, host=..., options=...)` or `d.server_with("bookshelf", host=..., options=...)` to configure server policies without subclassing MCP internals:

- `tool_meta`: metadata dictionary attached to every exposed MCP tool (`_meta`).
- `wrap_call`: async wrapper around each tool invocation for logging, metrics, or fairness.
- `max_concurrent_batches`: caps in-flight batch executions; slots remain held until work finishes.
- `deadline_s` and `on_deadline`: enforce an end-to-end call deadline (including queue wait). On timeout, already-committed write receipts are preserved, an interrupted write is marked `unknown` (`retry="reconcile"`), remaining writes stay `unstarted`, and `on_deadline` can return a continuation handle or custom outcome.
- `write_batch`: `"atomic"` (default: preflight-all, stop on first write failure) or `"independent"` (isolate each write item).
- `single_text` and `direct_call_result`: wire-response options for single-outcome text formatting and direct FastMCP calls.

**Sync vs async host threading:** When the host factory and all `Host` callbacks (`visible`, `authorize`, `run`) are synchronous, MCP runs the whole batch on a single worker thread — keeping thread affinity for thread-bound database connections without blocking the event loop. When all callbacks are `async`, MCP awaits them directly on the event loop without thread-pool hops. When a host mixes sync and `async` callbacks, `async` callbacks run on the event loop while sync callbacks are offloaded to worker threads (without single-thread affinity across callbacks).

### A local test server

The `host=` factory returns a `Host`. Pass the per-item context to `bound.invoke` inside its `run` callback. For a single-user fixture with immediate effects, the application can supply a fresh `State()` for each call.

```python
from uuid import uuid4

from mcp_dispatch import DispatchError, Host, Outcome


def local_request(ctx):
    def run(bound):
        state = State()
        try:
            value = bound.invoke(state)
        except DispatchError as exc:
            return Outcome("refused", exc.render(), error=exc.code, retry="fix")
        if bound.tool.writes:
            return Outcome("committed", value, receipt=f"local-{uuid4().hex}")
        return Outcome("read", value)

    return Host(visible=lambda tool, path: True, authorize=lambda bound: None, run=run)


def server():
    return dispatch().server("lab", host=local_request)
```

This fixture assumes refusal leaves state unchanged. A local receipt confirms the immediate effect only. Use the transaction example for shared or persistent data.

### Read decisions separately from the answer

An action can successfully return the literal payload `[error:Message]`. Read the outcome's `status`, even when the text looks like an error. MCP sets `isError` on any unsuccessful position and returns each decision under `structuredContent.items`. The CLI exits with 1 for an unsuccessful execution. If write two of three loses confirmation, keep the first receipt, reconcile the second write and leave the third unstarted. Never repeat the entire batch.

## A call as text

An assistant is taught a call as text: the tool, one space, one JSON object. When your host writes one into a hint, or reads one out of a text, use `mcp_dispatch.calltext` (standard library only) and keep no copy of the form:

```python
from mcp_dispatch import calltext

text = calltext.render("create", {"path": "shelf/add", "title": "Dune"})
# 'create {"path": "shelf/add", "title": "Dune"}'
calltext.parse(text)                 # ("create", {"path": "shelf/add", "title": "Dune"})
for found in calltext.find(note):    # every call in a longer text
    note[found.start:found.end]      # the call as written; also found.tool, found.arguments
```

`render` writes the arguments in the order you give them, so put `path` first. `parse` takes a text that is exactly one call and refuses anything after it. `find` raises `ValueError` that names the place when a call's JSON is broken; `skip_broken=True` leaves such a call out instead. Both take `tools=` (default: the standard tools, `None` for any lower-case name). A tool's name counts only as a word of its own: the end of `forget` or of a path is not a call.

## From a command line

Every action can be called without a client, with the same tool, path and arguments:

```
uv run mcp-dispatch call create shelf/add title=Dune author="Frank Herbert"
uv run mcp-dispatch call search q=herbert t=book
uv run mcp-dispatch call create '{"path": "shelf/add", "title": "Dune"}'
```

For a scoped CLI host, set `request_host = "my_package.host:request_host"` under `[tool.mcp-dispatch]`. Implement this zero-argument factory to authenticate the local user and return `scoped(account, storage)`. It also controls terminal help. Keep `call` and `--call` unset with this factory.

For a simple local adapter, a value is passed as its text and read by the action's type hints. What the actions get as `call` there is what a function of yours returns, named in the same table: `call = "my_package.host:store"`. It is called once for each call that is made. If it returns a context manager, that is entered for the one call and left after it: open a transaction there, commit it when the block ends, and roll it back when it ends with an exception, which is how a refused call leaves it. The command returns 0 when the call went well and 1 when it was refused.

## Check

```
uv run mcp-dispatch check
```

With `[tool.mcp-dispatch] host = ...` it checks this host: every plugin's docstrings and skills, and the size of the initial message. Nothing is pinned in a file: the paths and their arguments are what the functions say, and the tests that call them say what holds.
