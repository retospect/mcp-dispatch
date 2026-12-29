# Write a plugin for mcp-dispatch

mcp-dispatch puts a few tools in front of an assistant: `get`, `create`, `destroy`, `share` and `search`. Behind the first four are paths, `<package>/<action>`. A plugin is a Python class. Its registration gives its group of actions a path prefix. A Python distribution can ship several such registrations.

The assistant never sees your code. It sees help made from your signatures and docstrings, and the how-to guides (skills) you ship. So a docstring is interface text, and a check reads it as strictly as a compiler reads code.

- Your job: the class, its tagged methods with type hints and docstrings, the skills, one entry point.
- The library's job: the tools, checking a call's arguments against your type hints, help (a path ending in `?`), several calls in one (`{"calls": [...]}`), the search tool, listing and reading skills.

Run the check after every step and do not stop before it prints `ok`:

```
uv run mcp-dispatch check
```

Each line it prints names one thing to change.

## 1. The class and its entry point

```python
# src/my_package/plugin.py
from typing import Any, Literal

from pydantic import BaseModel, Field

from mcp_dispatch import CREATE, DispatchError, Plugin, action, searches


class Loan(BaseModel):
    book: str = Field(description="The book's id, as the search shows it.", examples=["b12"])
    to: str = Field(description="Who borrows it.", examples=["mira"])


class Shelf(Plugin):
    """Books on a shelf: what is there and who has borrowed one."""
```

The first line of the class docstring says what the package is for.

```toml
# pyproject.toml
[project.entry-points."mcp_dispatch.plugins"]
shelf = "my_package.plugin:Shelf"
```

The entry point's name is the package, the first part of every path (`shelf/add`): lower case, a-z 0-9 _ -. If the host you write for has its own entry point group, its instructions name it. After a change to `pyproject.toml`, `uv run` installs the project again by itself; with another tool, reinstall the project, or the entry point is not found.

## 2. An action

```python
    @action(CREATE)
    def add(
        self,
        call: Any,
        *,
        title: str,
        author: str | None = None,
        state: Literal["new", "used"] = "used",
    ) -> str:
        """Put a book on the shelf.

        Args:
            title: The book's title, e.g. "Dune".
            author: Who wrote it, e.g. "Frank Herbert".
            state: The condition it is in.

        Returns:
            The id of the book, for `shelf/lend`.

        Example:
            create {"path": "shelf/add", "title": "Dune", "author": "Frank Herbert"}
        """
        # internal notes go here, in a comment: help never reads comments
        book = call.add_book(title, author, state)  # `call` is the host's
        return f'{book} "{title}" is on the shelf'

    @action(CREATE)
    def lend(self, call: Any, request: Loan) -> str:
        """Record that someone has borrowed a book.

        Returns:
            Who has the book now.

        Example:
            create {"path": "shelf/lend", "book": "b12", "to": "mira"}
        """
        book, to = request.book, request.to
        if not call.has_book(book):
            raise DispatchError(
                "NotFound",
                f"no book has the id {book!r}",
                hint='search {"q": "<a word of its title>", "t": "book"} finds it',
            )
        call.lend_book(book, to)
        return f"{to} has {book}"
```

The tag names the tool the action is called through:

| Tag | For an action that |
|---|---|
| `GET` | only reads |
| `CREATE` | adds something or changes it, and can be undone or corrected |
| `DESTROY` | removes something for good |
| `SHARE` | gives someone access, changes it or takes it away |

The question for `DESTROY` and `SHARE` is "can it be undone?", not "does it delete?". A tag that names a tool the host does not have makes the whole package unavailable on that host; the check says so.

### Choose the input style

For a typed request, use one Pydantic model as in `lend`. Put `request: Loan` immediately after `call`. The client sends `book` and `to` as flat JSON keys. Declare descriptions, examples, constraints and JSON defaults on the fields. Check combinations with a model validator. Use `request.model_fields_set` to distinguish omitted fields from explicit null or an empty string. List the purpose, result and worked call in the docstring. Omit `Args:` because the fields already describe the inputs. Keep the same decorator. A search can take a typed request the same way.

For a short signature, use keyword-only arguments as in `add`. Pick one style for each action. Avoid aliases and reserve `path` and `calls` for dispatch. Read the resulting field help with `uv run mcp-dispatch help --exact shelf/lend/book`.

### Action conventions

- `def name(self, call, *, <arguments>) -> str`. `call` is what the host hands to every call (for example its connection and who is calling); the host's own instructions say what it holds. It is never listed under `Args:`.
- In this signature each caller argument is keyword-only, has a type hint and is one JSON key of the call. None may be called `path` or `calls`.
- The type hints are the validation. `Literal["new", "used"]` for a fixed set of values: the help lists them and anything else is refused before your code runs. `int`, `bool`, `list[str]`, `str | None = None` work as they read.
- Return text. Keep it compact, give the ids the assistant needs for its next call, and where one call usually follows, end with a line `next: <tool> {json}`.
- To refuse a call, raise `DispatchError(code, message, hint=...)` as `lend` does. Write the recovery call in `hint` as it is sent (`<tool> {json}`); dispatch renders follow-up guidance under the unified `next:` convention. Codes: `NotFound`, `BadInput`, `Forbidden`, `Conflict`.
- Keep one operation per action. Dispatch checks all items of a write batch before starting any write. Each started write has its own transaction. An unsuccessful write stops later writes and preserves earlier receipts.
- One plugin object serves every caller: keep nothing about a call on `self`.
- Keep the MCP surface as narrow as practical: one clear path and parameter name per operation, with no aliases (`t` for a kind, `q` for what to look for). When renaming or removing a path or argument, drop the old spelling cleanly instead of keeping legacy aliases or migration shims across restarts — assistants reload the current schema and help on restart.

### Response sizing, pagination and TOON

Every tool reply shares a 24 KB display budget across the items in a batch. Payloads that exceed their share are clipped with `…`, which hides data and forces retries.

- Return only the fields an assistant needs for its next step, and cap list actions with an explicit `limit` (small default, clear maximum).
- For large collections, paginate with a `limit` and `cursor` (or `offset`) argument and end the page with a `next: <tool> {json}` line for the following page instead of dumping everything into one reply.
- For homogeneous tabular records (lists of flat dicts with identical keys), serialize with `mcp_dispatch.toon.dump(rows)` rather than repeated JSON objects so more rows fit cleanly inside the 24 KB budget.

### Latency, deadlines and background continuation

- Keep actions fast by default: bound query depth, scan limits and external timeouts so interactive tool calls finish promptly.
- When an operation can take longer than an interactive turn (builds, bulk imports, long-running analyses), start the work asynchronously or submit it to a background job queue, return a compact handle and status immediately, and include a `next:` status call to check progress instead of blocking the tool call.

The docstring, Google style, written for an assistant that has never seen the code:

- First line: what the action does, at most 100 characters.
- For keyword-only inputs, `Args:` has one entry per argument, in the order of the signature. Each shows an example value, written `e.g. "Dune"`. An argument with a `Literal` or a `bool` hint needs none.
- `Returns:` what comes back.
- `Example:` exactly one call, written `<tool> {"path": "<package>/<action>", ...}` with `path` first. It must be a call the action accepts.
- No file, table or module names. At most 2000 characters; what an assistant needs only sometimes goes into a skill.
- If your linter wants every parameter documented (ruff `D417`), switch that rule off for plugin modules: `call` is not documented.

## 3. The search, if the package has things to find

There is one search, the tool `search`, and it takes no path. A package takes part with one method:

```python
    @searches(kinds=["book"])
    def find(self, call: Any, *, q: str, limit: int = 10) -> str:
        """Find books by a word of their title or author.

        Args:
            q: What to look for, e.g. "herbert".
            limit: How many at most, e.g. 5.

        Returns:
            One line per book: its id, title and author.

        Example:
            search {"q": "herbert", "t": "book"}
        """
        return "\n".join(call.find_books(q)[:limit]) or "No book matches."
```

`kinds` names the kinds it finds. A search with `"t": "book"` goes to this method; a search without `t` asks every package. The method is not a path of its own and is documented like an action.

## 4. Skills

A skill is a how-to guide: which calls to make for a task, in which order, and why. Write one when a task takes more than one call, or a decision that no single docstring can carry. It is a markdown file in `skills/` beside the module that defines the plugin class, here `src/my_package/skills/lend-a-book.md`. Its first line is the `---` that opens the header:

```markdown
---
title: Lend a book
summary: record who borrowed a book, and add the book first if it is new
answers:
  - how do I lend a book to someone?
  - someone took a book home, what do I record?
  - the book is not on the shelf yet, what now?
---

# Lend a book

1. Find the book: search {"q": "dune", "t": "book"}
2. If it is not there, add it first: create {"path": "shelf/add", "title": "Dune"}
3. Lend it: create {"path": "shelf/lend", "book": "<the book's id>", "to": "mira"}
```

- The file's name is the skill's name: lower case words with hyphens.
- The header has `title` and `summary`, one line each, and `answers`: the questions the skill answers, at least one and better three to six, in the words of someone who does not know the answer yet. The search matches a question against these three, so they decide whether the skill is found.
- No argument lists: the help has them. Say which calls, in which order, and why.
- Write every example call as `<tool> {json}`, the JSON exactly as it is sent: each is read as JSON and checked against the signatures. A blank for the assistant to fill is a string, quotes included: `"book": "<the book's id>"`. A number or a yes/no has no blank: write a real value, `"count": 5`, and say in the sentence what it stands for. `"count": <how many>` is not JSON and fails the check.
- Nothing is generated from a skill file and nothing is written beside it. A host reads the headers when it loads the package. A file it cannot read is left out there, and the check names it: run the check after adding or changing a skill.

An assistant finds a skill with `search {"q": "lend a book", "t": "skill"}` and reads it with `get {"path": "skill/get", "name": "lend-a-book"}`.

### Ship read-only defaults

Declare one directory beside your plugin. Include it in the wheel and keep it separate from `skills/`. Every regular file under it can be read in full. Keep private inputs outside it.

```python
from pathlib import Path
from mcp_dispatch import PackageFiles, Plugin

class Almanac(Plugin):
    """Seasonal references and calendar templates."""

    package_files = PackageFiles(
        Path(__file__).with_name("files"), indexed=("reference/",)
    )
```

TXT, JSON, TOML and Markdown are served as written, including headers and line endings. Large replies follow the host's display limit. If a format needs interpretation or validation, provide that behavior in the owning plugin. Skill files continue to use their existing header and body rules.

A relative root such as `Path("files")` starts beside the module that declares `package_files`. Changing the working directory or subclassing the plugin in a host leaves that location unchanged. An absolute root is used as given.

By default nothing is indexed. Select a literal file, a subtree ending in `/`, or `""` for the entire tree. Select only UTF-8 text. A missing selector fails the package check. Remove obsolete selectors with their targets. To withdraw all indexed files, ship an existing directory with `indexed=()`.

Names start with the registered plugin name, even if a host subclasses the plugin. Assert the exact expected `registry.files.names("almanac")` in an installed test. Read a template with `self.registry.files.read_bytes("almanac/templates/calendar.json")`. Use `read_text` for UTF-8. Rebuild the registry after adding or removing files. A body edit is visible on the next read.

## 5. Check, read it as the assistant will

```
uv run mcp-dispatch check             # run it in CI too
uv run mcp-dispatch help --exact shelf/    # what "shelf/?" answers: the actions
uv run mcp-dispatch help --exact shelf/add # what "shelf/add?" answers
```

Read the help once as if you had never seen the code: it is all the assistant has.

A unit test can bind an example directly against a fixture. For transaction and policy checks, use the scoped host in `uv run mcp-dispatch guide host` and the installed scenarios in `uv run mcp-dispatch guide testing`.

```python
from mcp_dispatch import Bound, Registry

from my_package.plugin import Shelf


class Books:  # stands in for what the host hands to every call
    def add_book(self, title, author, state):
        return "b12"


registry = Registry()
registry.register("shelf", Shelf)
found = registry.resolve("create", {"path": "shelf/add", "title": "Dune"})
assert isinstance(found, Bound)
assert "Dune" in found.run(Books())  # the argument is what the action gets as `call`
```

and one test keeps the check in the suite:

```python
from mcp_dispatch import Dispatch
from mcp_dispatch.check import problems


def test_everything_an_assistant_reads_is_in_order():
    dispatch = Dispatch()
    assert dispatch.find_plugins(), "no plugin was found: is its entry point listed?"
    assert problems(dispatch) == []
```

To check more of the contract in tests, call `check_skill_retrieval(dispatch)` (verifies every skill ranks #1 for its declared `answers:`), `run_examples(dispatch, make_call, allow_refusals=False)` (verifies docstring examples succeed without unexpected `DispatchError` refusals), and `assert_host_contract(dispatch, make_host)` (verifies host visibility non-leakage, batch preflight and outcome invariants).

Setting up a host (the tools, the first message, the server): `uv run mcp-dispatch guide host`.
