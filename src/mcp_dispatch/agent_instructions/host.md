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


if __name__ == "__main__":
    dispatch().server("bookshelf").run()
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
- Guide search and `best_skills` rank by meaning. Pass `skill_search="words"` to `Dispatch` or `Registry` for word matching without loading a model.
- Your own set: `Dispatch([Tool("read", "...", writes=False), Tool("write", "...")])`. `writes=False` marks a tool that changes nothing; `destructive=True` one whose actions cannot be undone, which a client may ask the person about. One tool must only read. A plugin is written for the names of the tools: with your own set, only plugins tagged for it load.

Search by meaning needs `mcp-dispatch[meaning]`. The first guide search loads `BAAI/bge-base-en-v1.5` and embeds the installed headers in memory. Set `FASTEMBED_CACHE_PATH` to reuse model files, including in an image with `HF_HUB_OFFLINE=1`. The default cache is `mcp-dispatch/fastembed` under `XDG_CACHE_HOME` or `~/.cache`. If the model is unavailable, the search matches by words and says so in the answer. A search for guides that none is close to answers "No skill matches"; beside the answers of other packages a guide is named only when it fits well and the search has two words or more.

## The plugins

`find_plugins()` takes note of every plugin installed under the entry point group (`Dispatch(group="my_host.plugins")` for a group of your own). `add("shelf", Shelf)` adds one class by hand. A plugin that was found is loaded when it is first used: at the first call or help for one of its paths, or when everything installed is asked for (`?`, a search, the skills). One that cannot be loaded then, or that is tagged for a tool you do not have, does not stop the host: calls for its paths are answered `[error:Unavailable]`, and the log has the reason. Run `uv run mcp-dispatch check` when you deploy the host: it loads every plugin and returns 1 when one cannot be loaded.

## What an assistant is told first

The initial message, the tools' descriptions and their schemas are read in every conversation, before the first call. Keep them small; `mcp-dispatch check` prints their size.

- `add_initial_message(text)` adds a part; the parts are joined in the order added. The whole has a limit of 2000 characters (`Dispatch(initial_limit=...)`).
- Say who the assistant works for, what the first call is if there is one, and how to find out more. `SKILL_SEARCH` is the line for the last: it names the search for how-to guides.
- A skill that every conversation needs: `add_initial_message(d.skill("lend-a-book"))`. One or two at most; every other skill is found when it is needed.
- What depends on who is calling (their own notes, the one or two skills that fit their role) cannot be in the initial message: a server has one. Put it in the answer of an action, and name that action in the initial message as the first call. Such an action can pick skills with `self.registry.best_skills("<what this caller does>", limit=2)`.
- If one call has to come first, say so in the search's description as well: `Dispatch(search="Search the books, after the start call has begun the conversation. ...")`, with the start call written out as your first message writes it. A tool called `search` is an obvious first call. On a host whose first message named its start call, conversations that began with one plain request began with the search in a third of the cases, and in none once the search's description said what comes before it.
- Every part here is a text an assistant acts on. Change one at a time and try the change with a real assistant before you ship it: `mcp_dispatch.trials.run_session` runs one that has your server's tools and nothing else, and reads what it called from the transcript.

## What an action gets as `call`

`server(name, call=make)` calls `make(ctx)` for every call and passes the result to the action as its first argument; `ctx` is the MCP context of the request. Left out, actions get `None`.

```python
store = Store("books.db")
dispatch().server("bookshelf", call=lambda ctx: store).run()
```

The server runs each call in a worker thread. An action's `DispatchError` reaches the assistant as `[error:Code] message` with a `hint:` line; any other exception is logged and answered as `[error:Internal]` without details.

## A server of your own

A host with its own sign-in, transactions or limits builds its FastMCP server itself and mounts the tools:

```python
mcp = FastMCP("notes", instructions=d.initial_message)  # and your own sign-in, routes, settings

async def run(ctx, bound):
    # one call: open the transaction (bound.tool.writes says of which kind),
    # build what the actions get as `call`, run, commit or roll back
    return await in_a_transaction(ctx, lambda call: bound.run(call))

d.mount(mcp, run)
```

`bound.action.path` names the call for a log; `bound.params` are its checked arguments. Let an action's `DispatchError` pass through `run`, so that your transaction rolls back: it reaches the assistant as `[error:Code] message` all the same. Any other exception is yours to log and to answer.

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

A value is passed as its text and read by the action's type hints. What the actions get as `call` there is what a function of yours returns, named in the same table: `call = "my_package.host:store"`. It is called once for each call that is made. If it returns a context manager, that is entered for the one call and left after it: open a transaction there, commit it when the block ends, and roll it back when it ends with an exception, which is how a refused call leaves it. The command returns 0 when the call went well and 1 when it was refused.

## Check

```
uv run mcp-dispatch check
```

With `[tool.mcp-dispatch] host = ...` it checks this host: every plugin's docstrings and skills, and the size of the initial message. Nothing is pinned in a file: the paths and their arguments are what the functions say, and the tests that call them say what holds.
