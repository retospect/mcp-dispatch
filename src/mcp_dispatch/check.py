"""Check the plugin descriptions, examples and help an assistant reads.

Run ``mcp-dispatch check`` in CI or check a host directly in a test::

    from mcp_dispatch.check import problems

    def test_the_plugins_are_documented():
        assert problems(my_dispatch) == []

A package's own tests hand over its plugin classes and need no host::

    from mcp_dispatch.check import integrity

    def test_the_package_is_fit_to_ship():
        assert integrity({"shelf": Shelf}) == []

The check walks every page of help without running actions. A package test
can pass a context factory to `integrity(..., call=...)` to run the examples
from each docstring and skill. The checker reads the registered functions and
the skill files directly.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any, Unpack

from mcp_dispatch import _action_checks, calltext
from mcp_dispatch import skills as skill_files
from mcp_dispatch._action_checks import (
    assert_host_contract as assert_host_contract,
)
from mcp_dispatch._action_checks import (
    check_skill_retrieval as check_skill_retrieval,
)
from mcp_dispatch._scenarios import check_scenarios as check_scenarios
from mcp_dispatch.dispatch import Dispatch, PluginOptions, _check_keywords
from mcp_dispatch.errors import UNAVAILABLE, DispatchError
from mcp_dispatch.registry import KIND_KEY as KIND_KEY
from mcp_dispatch.registry import (
    PATH_KEY,
    SEARCH_PATH,
    Action,
    Bound,
    Help,
    Package,
    Registry,
    sorted_by_name,
)
from mcp_dispatch.registry import Param as Param
from mcp_dispatch.skills import Skill
from mcp_dispatch.tags import Plugin, Tool

__all__ = [
    "assert_host_contract",
    "check_scenarios",
    "check_skill_retrieval",
    "integrity",
    "problems",
    "run_examples",
    "run_problems",
]

MAX_SUMMARY = 100  # characters of a docstring's first line (its first paragraph)
MAX_DOC = 2000  # characters of one action's docstring


def action_problems(registry: Registry, action: Action) -> list[str]:
    """What is wrong with one action's docstring, which is what an assistant
    reads about it."""
    where, doc, out = _action_checks.location(action), action.doc, []
    if not doc.summary:
        out.append(
            f"{where}: the docstring needs a first line that says what the action does"
        )
    elif len(doc.summary) > MAX_SUMMARY:
        out.append(
            f"{where}: the docstring's first line, all the text before the first"
            f" empty line, is {len(doc.summary)} characters; at most {MAX_SUMMARY}"
        )
    out.extend(_action_checks.argument_problems(action))
    if not doc.returns:
        out.append(f"{where}: the docstring needs `Returns:`, what comes back")
    for name in doc.unprinted:
        out.append(
            f"{where}: the docstring has a section `{name}:`, which help does not"
            " print; say it in the text above `Args:` or under `Returns:`"
        )
    out += _action_checks.example(registry, action)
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
    if searchers := registry.searchers():
        paths.append(SEARCH_PATH)
        params = sorted({KIND_KEY, *(p.name for a in searchers for p in a.params)})
        paths += [f"{SEARCH_PATH}/{name}" for name in params]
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
    out.extend(registry.files._errors)
    reported: set[str] = set()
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
            found_action = action_problems(registry, action)
            if found_action:
                reported.add(_action_checks.location(action))
            out += found_action
        found_skills = skill_problems(registry, package)
        for line in found_skills:
            reported.add(line.split(": ", 2)[0] + ": " + line.split(": ", 2)[1])
        out += found_skills
    out += _action_checks.scoped_problems(registry, reported)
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


def _take_calls(
    registry: Registry,
    where: str,
    text: str,
    seen: set[str],
    errors: list[str] | None,
) -> tuple[list[tuple[str, str, dict[str, Any]]], bool]:
    try:
        calls = list(registry.example_calls(text))
    except ValueError as exc:
        if errors is not None:
            errors.append(f"{where}: {exc}")
        return [], True
    added: list[tuple[str, str, dict[str, Any]]] = []
    for tool, arguments in calls:
        key = calltext.render(tool, arguments)
        if key not in seen:
            seen.add(key)
            added.append((where, tool, arguments))
    return added, bool(calls)


def _collect_shown(
    registry: Registry, *, errors: list[str] | None
) -> list[tuple[str, str, dict[str, Any]]]:
    found: list[tuple[str, str, dict[str, Any]]] = []
    seen: set[str] = set()
    for package in sorted_by_name(registry.packages):
        published = sorted_by_name(package.actions)
        if package.search is not None:
            published.append(package.search)
        for action in published:
            where = _action_checks.location(action)
            added, handled = _take_calls(
                registry, where, action.doc.example, seen, errors
            )
            found.extend(added)
            if errors is not None and not handled and action.doc.example.strip():
                errors.append(f"{where}: `Example:` contains no recognized call")
        if errors is not None and package.skills_dir is not None:
            errors.extend(_scanned(registry, package)[1])
    for skill in registry.skills.values():
        where = f"{skill.package}: skills/{skill.file.name}"
        found.extend(_take_calls(registry, where, skill.text, seen, errors)[0])
    return found


def shown_calls(registry: Registry) -> list[tuple[str, str, dict[str, Any]]]:
    """Every call that is shown to an assistant, once, with where it stands:
    the example of each action and of each package's search, then each call a
    skill names. One that cannot be read as a call is left out: the check
    names it."""
    return _collect_shown(registry, errors=None)


def _run_one(
    found: Bound,
    make: Make,
    refusals: tuple[type[BaseException], ...],
    *,
    strict_label: tuple[str, str] | None,
) -> str | None:
    try:
        with _made(make) as call:
            found.run(call)
    except DispatchError as exc:
        if exc.code == UNAVAILABLE:
            return f"cannot be run: {exc.message}"
        if strict_label is not None and strict_label[0] != strict_label[1]:
            return f"was refused ({exc.code}): {exc.message}"
    except refusals as exc:
        if strict_label is not None:
            return f"was refused ({type(exc).__name__}): {exc}"
    except Exception as exc:
        return f"raised {type(exc).__name__}: {exc}"
    return None


def _run_shown(
    dispatch: Dispatch,
    make: Make,
    *,
    refusals: tuple[type[BaseException], ...],
    allow_refusals: bool,
) -> list[str]:
    registry = dispatch.registry
    builtin_get = f"{registry.builtin_skills}/get" if registry.builtin_skills else ""
    out: list[str] = []
    calls = _collect_shown(registry, errors=None if allow_refusals else out)
    for where, tool, arguments in calls:
        shown = calltext.render(tool, arguments)
        try:
            found = registry.resolve(tool, arguments)
        except DispatchError as exc:
            if not allow_refusals:
                out.append(
                    f"{where}: {shown} is not accepted ({exc.code}): {exc.message}"
                )
            continue
        if not isinstance(found, Bound):
            if not allow_refusals:
                out.append(f"{where}: {shown} asks for help instead of running")
            continue
        strict_label = None if allow_refusals else (where, builtin_get)
        if issue := _run_one(found, make, refusals, strict_label=strict_label):
            out.append(f"{where}: {shown} {issue}")
    return out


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
    return _run_shown(dispatch, make, refusals=refusals, allow_refusals=True)


def run_examples(
    dispatch: Dispatch,
    make: Make,
    *,
    refusals: tuple[type[BaseException], ...] = (),
    allow_refusals: bool = False,
) -> list[str]:
    """Run every shown call with configurable refusal checking.

    When ``allow_refusals`` is ``False`` (the default), any non-built-in
    refusal (``DispatchError`` or ``refusals``) is reported as a problem so
    broken docstring or skill examples cannot pass silently.
    """
    return _run_shown(dispatch, make, refusals=refusals, allow_refusals=allow_refusals)


def integrity(
    plugins: Mapping[str, type[Plugin]],
    *,
    tools: Sequence[Tool] | None = None,
    texts: Mapping[str, str] | None = None,
    call: Make = _NO_CALL,
    refusals: tuple[type[BaseException], ...] = (),
    **options: Unpack[PluginOptions],
) -> list[str]:
    """The check for a package's own tests: its plugin classes by the names
    they are installed under, on a host with the standard tools, or with
    ``tools`` where they are written for a host with tools of its own. No
    entry point is looked up and nothing has to be installed.

    With ``call``, every call that is shown to an assistant is also run once
    (:func:`run_problems`): give a function that returns what the host hands
    to a call, ``call=lambda: store``. ``builtin_skills`` and ``doc_limit`` are
    the host's (:class:`Dispatch`)."""
    _check_keywords("integrity", tuple(options), PluginOptions.__optional_keys__)
    if not plugins:
        raise ValueError(
            "no plugin was handed over, so nothing would be checked:"
            ' integrity({"<package>": <the plugin class>})'
        )
    dispatch = Dispatch(tools, skill_search="words", **options)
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
