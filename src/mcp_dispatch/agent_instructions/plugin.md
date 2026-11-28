# Write a plugin for mcp-dispatch

mcp-dispatch puts a few tools in front of an assistant: `get`, `create`, `destroy`, `share` and `search`. Behind the first four are paths, `<package>/<action>`. A plugin is a Python class; its tagged methods are the actions of one package.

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

from mcp_dispatch import CREATE, DESTROY, GET, DispatchError, Plugin, action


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
            The id of the book, for `shelf/lend` and `shelf/remove`.

        Example:
            create {"path": "shelf/add", "title": "Dune", "author": "Frank Herbert"}
        """
        # internal notes go here, in a comment: help never reads comments
        ...
        return f'b12 "Dune" is on the shelf'
```

The tag names the tool the action is called through:

| Tag | For an action that |
|---|---|
| `GET` | only reads |
| `CREATE` | adds something or changes it, and can be undone or corrected |
| `DESTROY` | removes something for good |
| `SHARE` | gives someone access, changes it or takes it away |

The question for `DESTROY` and `SHARE` is "can it be undone?", not "does it delete?". A tag that names a tool the host does not have stops the host from starting.

The shape:

- `def name(self, call, *, <arguments>) -> str`. `call` is what the host hands to every call (for example its connection and who is calling); the host's own instructions say what it holds. It is never listed under `Args:`.
- Every other argument is keyword-only, has a type hint and is one JSON key of the call. None may be called `path` or `calls`.
- The type hints are the validation. `Literal["new", "used"]` for a fixed set of values: the help lists them and anything else is refused before your code runs. `int`, `bool`, `list[str]`, `str | None = None` work as they read.
- Return text. Keep it compact, give the ids the assistant needs for its next call, and where one call usually follows, end with a line `next: <tool> {json}`.
- To refuse a call, `raise DispatchError("NotFound", "no book has the id 'b99'", hint='get {"path": "shelf/list"} lists the books')`. Codes: `NotFound`, `BadInput`, `Forbidden`, `Conflict`.
- One action does one thing to one thing. For several, the assistant sends `{"calls": [{...}, {...}]}` and each runs on its own: do not add list forms of your arguments for that.
- One plugin object serves every caller: keep nothing about a call on `self`.
- Names are short where a short one is plain, and there is one name per thing, with no aliases: `t` for a kind, `q` for what to look for.

The docstring, Google style, written for an assistant that has never seen the code:

- First line: what the action does, at most 100 characters.
- `Args:` one entry per argument, in the order of the signature. Each shows an example value, written `e.g. "Dune"`. An argument with a `Literal` or a `bool` hint needs none.
- `Returns:` what comes back.
- `Example:` exactly one call, written `<tool> {"path": "<package>/<action>", ...}` with `path` first. It must be a call the action accepts.
- No file, table or module names. At most 2000 characters; what an assistant needs only sometimes goes into a skill.
- If your linter wants every parameter documented (ruff `D417`), switch that rule off for plugin modules: `call` is not documented.

## 3. The search, if the package has things to find

There is one search, the tool `search`, and it takes no path. A package takes part with one method:

```python
from mcp_dispatch import searches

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
```

`kinds` names the kinds it finds. A search with `"t": "book"` goes to this method; a search without `t` asks every package. The method is not a path of its own and is documented like an action.

## 4. Skills

A skill is a how-to guide: which calls to make for a task, in which order, and why. Write one when a task takes more than one call, or a decision that no single docstring can carry. It is a markdown file in `skills/` beside the module that defines the plugin class:

```markdown
<!-- src/my_package/skills/lend-a-book.md -->
---
title: Lend a book
summary: record who borrowed a book and get it back
answers:
  - how do I lend a book to someone?
  - who has a book right now?
  - how do I take a book back?
---

# Lend a book

1. Find the book: search {"q": "dune", "t": "book"}
2. Lend it: create {"path": "shelf/lend", "book": "<the book's id>", "to": "mira"}
3. When it comes back: create {"path": "shelf/return", "book": "<the book's id>"}
```

- The file's name is the skill's name: lower case words with hyphens.
- The header has `title` and `summary`, one line each, and `answers`: three to six questions the skill answers, in the words of someone who does not know the answer yet. The search matches a question against these three, so they decide whether the skill is found.
- No argument lists: the help has them. Say which calls, in which order, and why.
- Write every example call as `<tool> {json}`. Each is checked against the signatures. A string value may be a blank in angle brackets, `"<the book's id>"`.
- After adding or changing a skill, run `uv run mcp-dispatch update`. It writes `skills/index.json`, which a running host reads in place of the files. Commit it. A host refuses to start when the index does not list the files that are there.

An assistant finds a skill with `search {"q": "lend a book", "t": "skill"}` and reads it with `get {"path": "skill/get", "name": "lend-a-book"}`.

## 5. Check, update, read it as the assistant will

```
uv run mcp-dispatch update            # writes skills/index.json, then checks
uv run mcp-dispatch check             # checks only; run it in CI
uv run mcp-dispatch help shelf/       # what "shelf/?" answers: the actions
uv run mcp-dispatch help shelf/add    # what "shelf/add?" answers
```

Read the help once as if you had never seen the code: it is all the assistant has.

A test calls an action as an assistant does:

```python
from mcp_dispatch import Bound, Registry

registry = Registry()
registry.register("shelf", Shelf)
found = registry.resolve("create", {"path": "shelf/add", "title": "Dune"})
assert isinstance(found, Bound)
assert "Dune" in found.run(None)  # the argument is what the action gets as `call`
```

and one test keeps the check in the suite:

```python
from mcp_dispatch import Dispatch
from mcp_dispatch.check import problems


def test_everything_an_assistant_reads_is_in_order():
    dispatch = Dispatch()
    dispatch.find_plugins()
    assert problems(dispatch) == []
```

Setting up a host (the tools, the first message, the server): `uv run mcp-dispatch guide host`.
