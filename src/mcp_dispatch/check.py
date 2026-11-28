"""The check and the updater: what an assistant will read about a host's
plugins is checked, not reviewed.

``problems(dispatch)`` returns one line per thing that is wrong, each saying
what to change; an empty list means the plugins are fit to ship. Run it in CI
(``mcp-dispatch check``) or as a test::

    from mcp_dispatch.check import problems

    def test_the_plugins_are_documented():
        assert problems(my_dispatch) == []

``update(dispatch)`` writes what is generated: each plugin's
``skills/index.json`` and, when asked, the pinned contract.
"""

from __future__ import annotations

import inspect
import json
import shlex
from pathlib import Path
from typing import Any

from mcp_dispatch import skills as skill_files
from mcp_dispatch.dispatch import Dispatch
from mcp_dispatch.errors import DispatchError
from mcp_dispatch.registry import (
    KIND_KEY,
    SKILL_PACKAGE,
    Action,
    Bound,
    Package,
    Param,
    Registry,
)
from mcp_dispatch.skills import INDEX, UPDATE, Skill

MAX_SUMMARY = 100  # characters of a docstring's first line (its first paragraph)
MAX_DOC = 2000  # characters of one action's docstring


def _where(action: Action) -> str:
    if action.search:
        return f"{action.package}: the search ({action.name})"
    return action.path


def _shown(tool: str, arguments: dict[str, Any]) -> str:
    return f"{tool} {json.dumps(arguments, ensure_ascii=False)}"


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
    kind = arguments.get(KIND_KEY)
    if action.search and kind is not None and not isinstance(kind, str):
        return [
            f'{where}: the example searches with "{KIND_KEY}": {json.dumps(kind)};'
            f" `{KIND_KEY}` is one kind, written as text"
        ]
    if action.search and action.kinds and kind is not None:
        if not isinstance(kind, str) or kind.strip().lower() not in action.kinds:
            # at run time `t` chooses the package: this one would not be asked
            return [
                f'{where}: the example searches with "{KIND_KEY}": {json.dumps(kind)},'
                f" which this method does not find; its kinds are"
                f" {', '.join(action.kinds)}"
            ]
    return []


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
    if not doc.returns:
        out.append(f"{where}: the docstring needs `Returns:`, what comes back")
    for name in doc.unprinted:
        out.append(
            f"{where}: the docstring has a section `{name}:`, which help does not"
            " print; say it in the text above `Args:` or under `Returns:`"
        )
    out += _example(registry, action)
    size = len(inspect.getdoc(action.fn) or "")
    if size > MAX_DOC:
        out.append(
            f"{where}: the docstring is {size} characters; at most {MAX_DOC}."
            " What an assistant needs only sometimes goes into a skill"
        )
    return out


def _scanned(registry: Registry, package: Package) -> tuple[list[Skill], list[str]]:
    assert package.skills_dir is not None
    return skill_files.scan(package.name, package.skills_dir, tuple(registry.tools))


def skill_problems(registry: Registry, package: Package) -> list[str]:
    """What is wrong with a package's skills: a header, an example call, or
    an index that does not say what the headers say."""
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
                    f"{where}: {_shown(tool, arguments)} is not a call that is"
                    f" accepted: {exc.message}"
                )
                continue
            if not isinstance(found, Bound):
                out.append(
                    f"{where}: {_shown(tool, arguments)} asks for help; an"
                    " example in a skill is a call that does something"
                )
    index = package.skills_dir / INDEX
    if not out:
        if not index.is_file():
            if skills:
                out.append(f"{package.name}: skills/{INDEX} is missing; {UPDATE}")
        elif index.read_text(encoding="utf-8") != skill_files.index_text(skills):
            out.append(f"{package.name}: skills/{INDEX} is out of date; {UPDATE}")
    return out


def problems(dispatch: Dispatch, *, contract: Path | None = None) -> list[str]:
    """Everything that is wrong with what a host's plugins show an assistant,
    one line each; empty when nothing is."""
    registry = dispatch.registry
    out = []
    for package in registry.packages.values():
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
    try:
        dispatch.initial_message  # noqa: B018  (raises when it is too long)
    except ValueError as exc:
        out.append(str(exc))
    if contract is not None:
        # the command that writes this file, whether it was named by the
        # project's settings or by --contract
        write = f"run `mcp-dispatch update --contract {shlex.quote(str(contract))}`"
        if not contract.is_file():
            out.append(f"the pinned contract {contract} is missing; {write}")
        else:
            try:
                pinned = json.loads(contract.read_text(encoding="utf-8"))
            except ValueError as exc:
                out.append(
                    f"the pinned contract {contract} cannot be read ({exc!r}); {write}"
                )
            else:
                if pinned != _plain(registry.contract()):
                    out.append(
                        f"the paths or their arguments differ from the pinned contract"
                        f" {contract}. If the change is meant, {write}; callers will"
                        " have to follow it"
                    )
    return out


def plugins(registry: Registry) -> list[Package]:
    """The packages that plugins brought: all but the built-in one."""
    return [p for p in registry.packages.values() if p.name != SKILL_PACKAGE]


def nothing_found(dispatch: Dispatch) -> str:
    """What the command line says in place of ``ok`` when there is no plugin:
    a plugin whose entry point is missing would otherwise pass for one that
    is in order."""
    return (
        "no plugin was found, so nothing was checked. List the plugin class in"
        f' pyproject.toml under [project.entry-points."{dispatch.group}"] and'
        " install the project again (`uv run` does that by itself)"
    )


def _plain(value: Any) -> Any:
    return json.loads(json.dumps(value))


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


def update(dispatch: Dispatch, *, contract: Path | None = None) -> list[str]:
    """Write what is generated and say what was written. A skill that cannot
    be read stops it: ``ValueError`` with what is wrong."""
    registry = dispatch.registry
    wrong, done = [], []
    todo: list[tuple[Path, str]] = []
    for package in registry.packages.values():
        if package.skills_dir is None:
            continue
        skills, bad = _scanned(registry, package)
        wrong += bad
        if skills or (package.skills_dir / INDEX).exists():
            todo.append((package.skills_dir / INDEX, skill_files.index_text(skills)))
    if wrong:
        raise ValueError("\n".join(wrong))
    if contract is not None:
        text = json.dumps(registry.contract(), indent=1, ensure_ascii=False) + "\n"
        todo.append((contract, text))
    for file, text in todo:
        if file.is_file() and file.read_text(encoding="utf-8") == text:
            done.append(f"unchanged {file}")
        else:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
            done.append(f"wrote {file}")
    return done
