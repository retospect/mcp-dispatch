"""The check: what an assistant will read about a host's plugins is checked,
not reviewed.

``problems(dispatch)`` returns one line per thing that is wrong, each saying
what to change; an empty list means the plugins are fit to ship. Run it in CI
(``mcp-dispatch check``) or as a test::

    from mcp_dispatch.check import problems

    def test_the_plugins_are_documented():
        assert problems(my_dispatch) == []

A package's own tests hand over its plugin classes and need no host::

    from mcp_dispatch.check import integrity

    def test_the_package_is_fit_to_ship():
        assert integrity({"shelf": Shelf}) == []

The check walks as an assistant does: it asks for ``?``, then the help of each
package, each action and each argument, and has every page made. It runs when
a package is released, as that test, and when a host is deployed, on what is
installed there (``mcp-dispatch check``). It runs no action: it has nothing to
hand to one, and where a host is deployed it must not write.

A package's tests do have something to hand over, and run every call that is
shown to an assistant once (``integrity(..., call=...)``,
:func:`run_problems`): the example of each action and each call a skill
names. That is where a function that asks its host for a thing the host does
not have is found.

Nothing is generated and nothing is pinned in a file: the check reads the
functions and the skill files that a running host reads.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from mcp_dispatch import calltext
from mcp_dispatch import skills as skill_files
from mcp_dispatch.dispatch import Dispatch
from mcp_dispatch.errors import UNAVAILABLE, DispatchError
from mcp_dispatch.registry import (
    KIND_KEY,
    PATH_KEY,
    SEARCH_PATH,
    Action,
    Bound,
    Help,
    Package,
    Param,
    Registry,
    sorted_by_name,
)
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import Plugin, Tool

MAX_SUMMARY = 100  # characters of a docstring's first line (its first paragraph)
MAX_DOC = 2000  # characters of one action's docstring


def _where(action: Action) -> str:
    if action.search:
        return f"{action.package}: the search ({action.name})"
    return action.path


def _needs_example(p: Param) -> bool:
    """A fixed set of values is listed by the help itself and a yes/no
    argument has two; every other argument shows an example."""
    schema = p.adapter.json_schema()
    options = [s for s in schema.get("anyOf", [schema]) if s.get("type") != "null"]
    return not all(
        "enum" in s or "const" in s or s.get("type") == "boolean" for s in options
    )


def _example(registry: Registry, action: Action) -> list[str]:
    where = _where(action)
    path = "" if action.search else f'"path": "{action.path}", '
    form = f"{action.tool} {{{path}...}}"
    try:
        found = list(registry.example_calls(action.doc.example))
    except ValueError as exc:
        return [f"{where}: `Example:` {exc}"]
    if len(found) != 1:
        return [
            f"{where}: `Example:` needs exactly one call, written as {form};"
            f" found {len(found)}"
        ]
    tool, arguments = found[0]
    if tool != action.tool:
        return [
            f"{where}: the example goes through `{tool}`; the action is tagged"
            f" for `{action.tool}`: write it as {form}"
        ]
    if not action.search and arguments.get("path") != action.path:
        return [
            f'{where}: the example\'s "path" is {json.dumps(arguments.get("path"))};'
            f" write it as {form}"
        ]
    if not action.search and next(iter(arguments)) != "path":
        return [
            f'{where}: the example has "path" after other keys; write it first: {form}'
        ]
    if action.search and "path" in arguments:
        return [f"{where}: a search takes no path: write the example as {form}"]
    try:
        if action.search:
            # this package's part of the search, whoever else takes part
            registry.bind_search(action, arguments)
        else:
            registry.resolve(tool, arguments)
    except DispatchError as exc:
        return [f"{where}: the example is not a call it accepts: {exc.message}"]
    return _search_kind(action, arguments.get(KIND_KEY)) if action.search else []


def _search_kind(action: Action, kind: object) -> list[str]:
    """The example must reach the search handler that supplied it."""
    where = _where(action)
    if kind is not None and not isinstance(kind, str):
        return [
            f'{where}: the example searches with "{KIND_KEY}": {json.dumps(kind)};'
            f" `{KIND_KEY}` is one kind, written as text"
        ]
    if action.kinds and kind is not None:
        if not isinstance(kind, str) or kind.strip().lower() not in action.kinds:
            # at run time `t` chooses the package: this one would not be asked
            return [
                f'{where}: the example searches with "{KIND_KEY}": {json.dumps(kind)},'
                f" which this method does not find; its kinds are"
                f" {', '.join(action.kinds)}"
            ]
    return []


def _argument_problems(action: Action) -> list[str]:
    where, doc = _where(action), action.doc
    out: list[str] = []
    names = [p.name for p in action.params]
    if names != list(doc.args):
        out.append(
            f"{where}: `Args:` has {', '.join(doc.args) or 'no entry'}; the"
            f" signature has {', '.join(names) or 'no argument'}. One entry per"
            " argument, in the signature's order, and none for the call context"
        )
    for p in action.params:
        if p.name in doc.args and not p.text:
            out.append(f"{where}: the argument `{p.name}` needs a description")
        elif p.name in doc.args and _needs_example(p) and "e.g." not in p.text:
            out.append(
                f"{where}: the argument `{p.name}` needs an example value in its"
                ' description, written as: e.g. "..."'
            )
    return out


def action_problems(registry: Registry, action: Action) -> list[str]:
    """What is wrong with one action's docstring, which is what an assistant
    reads about it."""
    where, doc, out = _where(action), action.doc, []
    if not doc.summary:
        out.append(
            f"{where}: the docstring needs a first line that says what the action does"
        )
    elif len(doc.summary) > MAX_SUMMARY:
        out.append(
            f"{where}: the docstring's first line, all the text before the first"
            f" empty line, is {len(doc.summary)} characters; at most {MAX_SUMMARY}"
        )
    out.extend(_argument_problems(action))
    if not doc.returns:
        out.append(f"{where}: the docstring needs `Returns:`, what comes back")
    for name in doc.unprinted:
        out.append(
            f"{where}: the docstring has a section `{name}:`, which help does not"
            " print; say it in the text above `Args:` or under `Returns:`"
        )
    out += _example(registry, action)
    size = len(inspect.getdoc(action.fn) or "")
    limit = MAX_DOC if registry.doc_limit is None else registry.doc_limit
    if size > limit:
        out.append(
            f"{where}: the docstring is {size} characters; at most {limit}."
            " What an assistant needs only sometimes goes into a skill"
        )
    return out


def _scanned(registry: Registry, package: Package) -> tuple[list[Skill], list[str]]:
    assert package.skills_dir is not None
    return skill_files.scan(package.name, package.skills_dir, tuple(registry.tools))


def skill_problems(registry: Registry, package: Package) -> list[str]:
    """What is wrong with a package's skills: a header or an example call."""
    if package.skills_dir is None:
        return []
    skills, out = _scanned(registry, package)
    for skill in skills:
        where = f"{package.name}: skills/{skill.file.name}"
        for tool, arguments in registry.example_calls(skill.text):
            try:
                found = registry.resolve(tool, arguments)
            except DispatchError as exc:
                out.append(
                    f"{where}: {calltext.render(tool, arguments)} is not a call that is"
                    f" accepted: {exc.message}"
                )
                continue
            if not isinstance(found, Bound):
                out.append(
                    f"{where}: {calltext.render(tool, arguments)} asks for help; an"
                    " example in a skill is a call that does something"
                )
    return out


def help_paths(registry: Registry) -> list[str]:
    """Every path an assistant can ask help for, without its question mark,
    from the top down: everything installed, the search, each package, each
    of its actions, each of their arguments."""
    paths = [""]
    if registry.searchers():
        paths.append(SEARCH_PATH)
    for package in sorted_by_name(registry.packages):
        paths.append(f"{package.name}/")
        for action in sorted_by_name(package.actions):
            paths.append(action.path)
            paths += [f"{action.path}/{p.name}" for p in action.params]
    return paths


def walk(registry: Registry) -> list[str]:
    """Ask for help as an assistant does, page by page, and say which page is
    not answered. Every page is made: one that cannot be would otherwise be
    found by the assistant that asks for it."""
    out = []
    for path in help_paths(registry):
        arguments = {PATH_KEY: f"{path}?"}
        asked = calltext.render(registry.read_tool, arguments)
        try:
            found = registry.resolve(registry.read_tool, arguments)
        except DispatchError as exc:
            out.append(f"{asked} is refused: {exc.message}")
            continue
        except Exception as exc:
            out.append(f"{asked} cannot be answered: {type(exc).__name__}: {exc}")
            continue
        if not isinstance(found, Help) or not found.text.strip():
            out.append(f"{asked} is answered with no help")
    return out


def text_problems(registry: Registry, texts: Mapping[str, str]) -> list[str]:
    """What is wrong with the calls a host names in texts of its own (what it
    tells a client first, an instruction it ships): each ``<tool> {json}`` in
    them is a call that is accepted, or help. ``texts`` is each text by what
    it is called in a problem's line."""
    out = []
    for name, text in texts.items():
        try:
            calls = list(registry.example_calls(text))
        except ValueError as exc:
            out.append(f"{name}: {exc}")
            continue
        for tool, arguments in calls:
            try:
                registry.resolve(tool, arguments)
            except DispatchError as exc:
                out.append(
                    f"{name}: {calltext.render(tool, arguments)} is not a call that is"
                    f" accepted: {exc.message}"
                )
    return out


def problems(
    dispatch: Dispatch, *, texts: Mapping[str, str] | None = None
) -> list[str]:
    """Everything that is wrong with what a host's plugins show an assistant,
    one line each; empty when nothing is. ``texts`` are texts of the host's
    own that name calls (see :func:`text_problems`)."""
    registry = dispatch.registry
    packages = registry.packages  # asking for them loads every one
    # a plugin that cannot be loaded: nothing of it can be checked
    out = [registry.unavailable[name] for name in sorted(registry.unavailable)]
    for package in packages.values():
        if not package.doc.summary:
            out.append(
                f"{package.name}: the plugin class needs a docstring whose first"
                " line says what the package is for"
            )
        published = [*package.actions.values()]
        if package.search is not None:
            published.append(package.search)
        for action in sorted(published, key=lambda a: a.name):
            out += action_problems(registry, action)
        out += skill_problems(registry, package)
    out += walk(registry)
    try:
        dispatch.initial_message  # noqa: B018  (raises when it is too long)
    except ValueError as exc:
        out.append(str(exc))
    out += text_problems(registry, texts or {})
    return out


#: what a test hands to :func:`run_problems`: a function without arguments,
#: called once for every call that is run. What it returns is handed to the
#: action; a context manager is entered for that one call and left after it
Make = Callable[[], Any]
_NO_CALL: Any = object()


@contextmanager
def _made(make: Make) -> Iterator[Any]:
    handed = make()
    if hasattr(handed, "__enter__") and hasattr(handed, "__exit__"):
        with handed as inside:
            yield inside
    else:
        yield handed


def shown_calls(registry: Registry) -> list[tuple[str, str, dict[str, Any]]]:
    """Every call that is shown to an assistant, once, with where it stands:
    the example of each action and of each package's search, then each call a
    skill names. One that cannot be read as a call is left out: the check
    names it."""
    found: list[tuple[str, str, dict[str, Any]]] = []
    seen = set()

    def take(where: str, text: str) -> None:
        try:
            calls = list(registry.example_calls(text))
        except ValueError:
            return
        for tool, arguments in calls:
            key = calltext.render(tool, arguments)
            if key not in seen:
                seen.add(key)
                found.append((where, tool, arguments))

    for package in sorted_by_name(registry.packages):
        published = sorted_by_name(package.actions)
        if package.search is not None:
            published.append(package.search)
        for action in published:
            take(_where(action), action.doc.example)
    for skill in registry.skills.values():
        take(f"{skill.package}: skills/{skill.file.name}", skill.text)
    return found


def run_problems(
    dispatch: Dispatch,
    make: Make,
    *,
    refusals: tuple[type[BaseException], ...] = (),
) -> list[str]:
    """Run every call that is shown to an assistant once, and say which does
    not get as far as its function, or raises there.

    ``make`` gives what the host hands to a call (see :data:`Make`): a test
    opens a transaction there and rolls it back, so that nothing a call
    writes is kept. A call may be refused by its action: a blank such as
    ``"<the book's id>"`` names nothing that is there, and the refusal shows
    that the function was reached, which is what is asked here. ``refusals``
    are the host's own exceptions that are refusals, beside ``DispatchError``.
    """
    registry = dispatch.registry
    out = []
    for where, tool, arguments in shown_calls(registry):
        shown = calltext.render(tool, arguments)
        try:
            found = registry.resolve(tool, arguments)
        except DispatchError:
            continue  # not a call that is accepted: the check says so
        if not isinstance(found, Bound):
            continue
        try:
            with _made(make) as call:
                found.run(call)
        except DispatchError as exc:
            if exc.code == UNAVAILABLE:
                out.append(f"{where}: {shown} cannot be run: {exc.message}")
        except refusals:
            pass
        except Exception as exc:
            out.append(f"{where}: {shown} raised {type(exc).__name__}: {exc}")
    return out


def integrity(
    plugins: Mapping[str, type[Plugin]],
    *,
    tools: Sequence[Tool] | None = None,
    texts: Mapping[str, str] | None = None,
    call: Make = _NO_CALL,
    refusals: tuple[type[BaseException], ...] = (),
    builtin_skills: bool = True,
    doc_limit: int | None = None,
) -> list[str]:
    """The check for a package's own tests: its plugin classes by the names
    they are installed under, on a host with the standard tools, or with
    ``tools`` where they are written for a host with tools of its own. No
    entry point is looked up and nothing has to be installed.

    With ``call``, every call that is shown to an assistant is also run once
    (:func:`run_problems`): give a function that returns what the host hands
    to a call, ``call=lambda: store``. ``builtin_skills`` and ``doc_limit`` are
    the host's (:class:`Dispatch`)."""
    if not plugins:
        raise ValueError(
            "no plugin was handed over, so nothing would be checked:"
            ' integrity({"<package>": <the plugin class>})'
        )
    dispatch = Dispatch(
        tools,
        skill_search="words",
        builtin_skills=builtin_skills,
        doc_limit=doc_limit,
    )
    for name, plugin in plugins.items():
        dispatch.add(name, plugin)
    out = problems(dispatch, texts=texts)
    if call is not _NO_CALL:
        out += run_problems(dispatch, call, refusals=refusals)
    return out


def plugins(registry: Registry) -> list[Package]:
    """The packages that plugins brought: all but the built-in one."""
    return [p for p in registry.packages.values() if p.name != registry.builtin_skills]


def nothing_found(dispatch: Dispatch) -> str:
    """What the command line says in place of ``ok`` when there is no plugin:
    a plugin whose entry point is missing would otherwise pass for one that
    is in order."""
    return (
        "no plugin was found, so nothing was checked. List the plugin class in"
        f' pyproject.toml under [project.entry-points."{dispatch.group}"] and'
        " install the project again (`uv run` does that by itself)"
    )


def summary(dispatch: Dispatch) -> str:
    """One line on what was checked and how much is read before a first call."""
    registry = dispatch.registry
    # what the plugins brought; the built-in package is not theirs
    found = plugins(registry)
    actions = sum(len(p.actions) + (p.search is not None) for p in found)
    sizes = dispatch.first_read()
    tools = sum(n for name, n in sizes.items() if name != "initial message")
    return (
        f"ok: {_count(len(found), 'package')},"
        f" {_count(actions, 'published method')},"
        f" {_count(len(registry.skills), 'skill')}. Read before the first call:"
        f" {sum(sizes.values())} characters (the initial message"
        f" {sizes['initial message']}, {len(sizes) - 1} tools {tools})."
    )


def _count(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}s"
