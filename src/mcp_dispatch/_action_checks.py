"""Check each advertised argument and bind the example to the declared action."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from typing import Any

from mcp_dispatch._execution import Host, Outcome
from mcp_dispatch._scope import scoped
from mcp_dispatch.dispatch import Dispatch
from mcp_dispatch.errors import DispatchError
from mcp_dispatch.registry import (
    CALLS_KEY,
    KIND_KEY,
    PATH_KEY,
    Action,
    Package,
    Param,
    Registry,
    sorted_by_name,
)


def location(action: Action) -> str:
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


def example(registry: Registry, action: Action) -> list[str]:
    where = location(action)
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
    where = location(action)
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


def argument_problems(action: Action) -> list[str]:
    where, doc = location(action), action.doc
    out: list[str] = []
    names = [p.name for p in action.params]
    if any(p.typed for p in action.params):
        for p in action.params:
            if not p.text:
                out.append(
                    f"{where}: describe the field `{p.name}` on the request model"
                )
            elif _needs_example(p) and "e.g." not in p.text:
                out.append(
                    f"{where}: the field `{p.name}` on the request model needs an"
                    ' example (`Field(examples=[...])` or `e.g. "..."` in its'
                    " description)"
                )
        return out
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


def _scoped_action_problems(
    orig: Action, visible: Action | None, reported: set[str]
) -> list[str]:
    where = location(orig)
    if where in reported:
        return []
    if visible is None:
        return [f"{where}: hidden under an allow-all scope"]
    out: list[str] = []
    for field_name, before, after in (
        ("summary", orig.doc.summary, visible.doc.summary),
        ("Returns", orig.doc.returns, visible.doc.returns),
        ("Example", orig.doc.example, visible.doc.example),
    ):
        if before and not after:
            out.append(
                f"{where}: `{field_name}` was blanked under an allow-all scope"
                " (check path references)"
            )
    for before_p, after_p in zip(orig.params, visible.params, strict=True):
        if before_p.text and not after_p.text:
            out.append(
                f"{where}: description of `{before_p.name}` was blanked under an"
                " allow-all scope (check path references)"
            )
    return out


def _scoped_package_problems(
    orig: Package, visible: Package | None, reported: set[str]
) -> list[str]:
    if visible is None:
        return [f"{orig.name}: hidden under an allow-all scope"]
    out: list[str] = []
    if orig.doc.summary and not visible.doc.summary:
        out.append(
            f"{orig.name}: summary was blanked under an allow-all scope"
            " (check path references)"
        )
    for name, action in sorted(orig.actions.items()):
        out.extend(_scoped_action_problems(action, visible.actions.get(name), reported))
    if orig.search is not None:
        out.extend(_scoped_action_problems(orig.search, visible.search, reported))
    return out


def scoped_problems(registry: Registry, reported: set[str]) -> list[str]:
    """Verify an allow-all scope does not silently hide skills or blank help."""
    view = scoped(registry, lambda _tool, _path: True)
    view.names()
    out: list[str] = []
    for pkg in sorted_by_name(registry.packages):
        if not (pkg.actions or pkg.search):
            continue
        out.extend(_scoped_package_problems(pkg, view.packages.get(pkg.name), reported))
    for skill in sorted(registry.skills.values(), key=lambda s: (s.package, s.name)):
        where = f"{skill.package}: skills/{skill.file.name}"
        if where not in reported and skill.name not in view.skills:
            out.append(
                f"{where}: hidden under an allow-all scope (check path or tool"
                " references)"
            )
    return out


def check_skill_retrieval(
    dispatch: Dispatch, queries: Sequence[tuple[str, str]] | None = None
) -> list[str]:
    """Verify each skill ranks #1 for its declared ``answers:`` or given queries.

    Pass ``queries`` as ``(query, expected_skill_name)`` pairs to test custom
    phrasings; omit it to test every ``answers:`` entry across all installed
    skills. Returns one actionable line per miss, empty when all rank #1.
    """
    registry = dispatch.registry
    _ = registry.packages
    skills = registry.skills
    cases = (
        [
            (question, skill.name)
            for skill in sorted(skills.values(), key=lambda s: (s.package, s.name))
            for question in skill.answers
        ]
        if queries is None
        else list(queries)
    )
    out: list[str] = []
    for query, expected in cases:
        if expected not in skills:
            out.append(f"{expected}: skill is not installed (for query {query!r})")
            continue
        hits = registry.best_skills(query, limit=3)
        if not hits:
            out.append(f"{expected}: query {query!r} matched no skill")
        elif hits[0].name != expected:
            top = ", ".join(s.name for s in hits)
            out.append(
                f"{expected}: query {query!r} ranked {hits[0].name!r} #1 instead"
                f" (top: {top})"
            )
    return out


type HostFactory = Callable[[], Host | AbstractContextManager[Host]]


@contextmanager
def _enter_host(make_host: HostFactory) -> Iterator[Host]:
    made = make_host()
    if hasattr(made, "__enter__") and hasattr(made, "__exit__"):
        with made as entered:
            yield entered
    else:
        yield made


def _check_deny_all(dispatch: Dispatch) -> list[str]:
    deny = Host(
        lambda _tool, _path: False,
        lambda _bound: None,
        lambda _bound: Outcome("refused", error="Forbidden"),
    )
    view = scoped(dispatch.registry, deny.visible)
    out: list[str] = []
    if view.tools or view.names() or view.skills:
        out.append("deny-all scope exposed tools, packages, or skills")
    results = dispatch.execute(dispatch.registry.read_tool, {PATH_KEY: "?"}, host=deny)
    if len(results) != 1 or results[0].status != "refused":
        out.append("deny-all host did not refuse root help call")
        return out
    payload = str(results[0].payload or "")
    for name in sorted(dispatch.registry.packages):
        if name != dispatch.registry.builtin_skills and re.search(
            rf"\b{re.escape(name)}/", payload
        ):
            out.append(f"deny-all refusal leaked package {name!r}")
    return out


def _hidden_actions(registry: Registry, view: Registry) -> list[Action]:
    visible_paths = {a.path for p in view.packages.values() for a in p.actions.values()}
    return [
        action
        for pkg in sorted_by_name(registry.packages)
        for action in sorted_by_name(pkg.actions)
        if action.path not in visible_paths
    ]


def _check_hidden_surface(dispatch: Dispatch, host: Host) -> list[str]:
    registry = dispatch.registry
    view = scoped(registry, host.visible)
    view.names()
    out: list[str] = []
    read_tool = registry.read_tool
    hidden_pkgs = sorted(set(registry.packages) - set(view.packages))
    if read_tool in view.tools and hidden_pkgs:
        root_help = view.help("")
        for pkg in hidden_pkgs:
            if re.search(rf"(?m)^- {re.escape(pkg)}:", root_help):
                out.append(f"root help leaked hidden package {pkg!r}")
    for action in _hidden_actions(registry, view):
        res = dispatch.execute(action.tool, {PATH_KEY: action.path}, host=host)
        if not res or res[0].status != "refused":
            out.append(f"hidden action {action.path!r} was not refused")
        elif action.doc.summary and action.doc.summary in str(res[0].payload or ""):
            out.append(f"hidden action {action.path!r} refusal leaked docstring")
    visible_paths = {a.path for p in view.packages.values() for a in p.actions.values()}
    if "skill/get" in visible_paths:
        for name in sorted(set(registry.skills) - set(view.skills)):
            res = dispatch.execute(
                read_tool, {PATH_KEY: "skill/get", "name": name}, host=host
            )
            if not res or res[0].status != "refused":
                out.append(f"hidden skill {name!r} was not refused via skill/get")
    return out


def _sample_call(view: Registry, *, writes: bool) -> tuple[str, dict[str, Any]] | None:
    if not writes:
        visible = {a.path for p in view.packages.values() for a in p.actions.values()}
        for safe in ("skill/list", "package-file/get"):
            if safe in visible:
                return view.read_tool, {PATH_KEY: safe}
    for pkg in sorted_by_name(view.packages):
        for action in sorted_by_name(pkg.actions):
            tool = view.tools.get(action.tool)
            if not tool or tool.writes != writes:
                continue
            try:
                found = list(view.example_calls(action.doc.example))
            except ValueError:
                continue
            if len(found) == 1 and found[0][0] == action.tool:
                return found[0]
    return None


def _check_harmless_read(
    dispatch: Dispatch, make_host: HostFactory, sample: tuple[str, dict[str, Any]]
) -> list[str]:
    rtool, rargs = sample
    with _enter_host(make_host) as host:
        res = dispatch.execute(rtool, rargs, host=host)
    if len(res) != 1 or res[0].status in ("failed", "unknown"):
        status = res[0].status if res else "empty"
        err = res[0].error if res else None
        return [
            f"harmless read {rargs.get(PATH_KEY)!r} did not complete in host.run"
            f" ({status}/{err})"
        ]
    return []


def _check_execution(dispatch: Dispatch, make_host: HostFactory) -> list[str]:
    out: list[str] = []
    read_tool = dispatch.registry.read_tool
    missing = {PATH_KEY: "__contract_missing__/__missing__"}
    with _enter_host(make_host) as host:
        view = scoped(dispatch.registry, host.visible)
        view.names()
        if read_tool in view.tools:
            batch = dispatch.execute(
                read_tool, {CALLS_KEY: [{PATH_KEY: "?"}, missing]}, host=host
            )
            if (
                len(batch) != 2
                or batch[0].status != "read"
                or batch[1].status != "refused"
            ):
                out.append(
                    "read batch partial-failure violated: expected [read, refused]"
                )
        read_sample = _sample_call(view, writes=False)
        write_sample = _sample_call(view, writes=True)
    if read_sample is not None:
        out.extend(_check_harmless_read(dispatch, make_host, read_sample))
    if write_sample is not None:
        wtool, wargs = write_sample
        with _enter_host(make_host) as host:
            batch = dispatch.execute(wtool, {CALLS_KEY: [wargs, missing]}, host=host)
            if (
                len(batch) != 2
                or batch[0].status not in ("unstarted", "refused")
                or batch[1].status != "refused"
            ):
                out.append(
                    f"write batch preflight on {wtool} did not hold writes on"
                    " invalid batch item"
                )
    return out


def assert_host_contract(dispatch: Dispatch, make_host: HostFactory) -> None:
    """Assert host visibility, read execution, and batch preflight invariants.

    ``make_host`` is a zero-argument callable returning a fresh :class:`Host`
    or a context manager yielding one. Raises :class:`AssertionError` listing
    every contract violation found.
    """
    _ = dispatch.registry.packages
    problems: list[str] = _check_deny_all(dispatch)
    with _enter_host(make_host) as host:
        if not isinstance(host, Host) or not all(
            callable(fn) for fn in (host.visible, host.authorize, host.run)
        ):
            raise AssertionError("make_host must supply a Host with callable hooks")
        problems.extend(_check_hidden_surface(dispatch, host))
    problems.extend(_check_execution(dispatch, make_host))
    if problems:
        raise AssertionError("\n".join(problems))
