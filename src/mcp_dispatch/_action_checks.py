"""Check each advertised argument and bind the example to the declared action."""

from __future__ import annotations

import inspect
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
    Bound,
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
    parts = [
        (f"`{k}`", getattr(orig.doc, attr), getattr(visible.doc, attr))
        for k, attr in (
            ("summary", "summary"),
            ("Returns", "returns"),
            ("Example", "example"),
        )
    ] + [
        (f"description of `{a.name}`", a.text, b.text)
        for a, b in zip(orig.params, visible.params, strict=True)
    ]
    return [
        f"{where}: {label} was blanked under an allow-all scope (check path references)"
        for label, before, after in parts
        if before and not after
    ]


def _scoped_package_problems(
    orig: Package, visible: Package | None, reported: set[str]
) -> list[str]:
    if visible is None:
        return [f"{orig.name}: hidden under an allow-all scope"]
    out = (
        [f"{orig.name}: summary was blanked under an allow-all scope"]
        if orig.doc.summary and not visible.doc.summary
        else []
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
        if pkg.actions or pkg.search:
            out.extend(
                _scoped_package_problems(pkg, view.packages.get(pkg.name), reported)
            )
    for s in sorted(registry.skills.values(), key=lambda s: (s.package, s.name)):
        where = f"{s.package}: skills/{s.file.name}"
        if where not in reported and s.name not in view.skills:
            out.append(f"{where}: hidden under an allow-all scope")
    return out


def check_skill_retrieval(
    dispatch: Dispatch, queries: Sequence[tuple[str, str]] | None = None
) -> list[str]:
    """Verify each skill ranks #1 for its declared ``answers:`` or given queries."""
    registry = dispatch.registry
    _ = registry.packages
    skills = registry.skills
    by_name = sorted(skills.values(), key=lambda s: (s.package, s.name))
    cases = (
        [(q, s.name) for s in by_name for q in s.answers]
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
                f"{expected}: query {query!r} ranked {hits[0].name!r} #1 (top: {top})"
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
        lambda _t, _p: False,
        lambda _b: None,
        lambda _b: Outcome("refused", error="Forbidden"),
    )
    view = scoped(dispatch.registry, deny.visible)
    out = (
        ["deny-all scope exposed surface"]
        if (view.tools or view.names() or view.skills)
        else []
    )
    res = dispatch.execute(dispatch.registry.read_tool, {PATH_KEY: "?"}, host=deny)
    if len(res) != 1 or res[0].status != "refused":
        return [*out, "deny-all host did not refuse root help call"]
    payload = str(res[0].payload or "")
    out.extend(
        f"deny-all refusal leaked package {name!r}"
        for name in sorted(dispatch.registry.packages)
        if name != dispatch.registry.builtin_skills
        and re.search(rf"\b{re.escape(name)}/", payload)
    )
    return out


def _check_hidden_searchers(
    dispatch: Dispatch, view: Registry, host: Host
) -> list[str]:
    visible = view.searchers()
    visible_pkgs = {a.package for a in visible}
    hidden = [
        pkg.search
        for pkg in sorted_by_name(dispatch.registry.packages)
        if pkg.search is not None and pkg.name not in visible_pkgs
    ]
    if not hidden:
        return []
    out: list[str] = []
    if visible:
        search_help = view.help("search")
        out.extend(
            f"search help leaked hidden searcher {a.package!r}"
            for a in hidden
            if f"[{a.package}]" in search_help
        )
    visible_kinds = {k for a in visible for k in a.kinds}
    if any(not a.kinds for a in visible):
        return out
    for a in hidden:
        exclusive = [k for k in a.kinds if k not in visible_kinds]
        if not exclusive:
            continue
        res = dispatch.execute(a.tool, {KIND_KEY: exclusive[0], "q": "test"}, host=host)
        if not res or res[0].status != "refused":
            out.append(f"hidden searcher {a.package!r} was not refused")
        elif a.doc.summary and a.doc.summary in str(res[0].payload or ""):
            out.append(f"hidden searcher {a.package!r} refusal leaked docstring")
    return out


def _check_hidden_surface(dispatch: Dispatch, host: Host) -> list[str]:
    registry = dispatch.registry
    view = scoped(registry, host.visible)
    view.names()
    out: list[str] = []
    read_tool = registry.read_tool
    hidden_pkgs = sorted(set(registry.packages) - set(view.packages))
    if read_tool in view.tools and hidden_pkgs:
        root_help = view.help("")
        out.extend(
            f"root help leaked hidden package {pkg!r}"
            for pkg in hidden_pkgs
            if re.search(rf"(?m)^- {re.escape(pkg)}:", root_help)
        )
    visible_paths = {a.path for p in view.packages.values() for a in p.actions.values()}
    for pkg in sorted_by_name(registry.packages):
        for action in sorted_by_name(pkg.actions):
            if action.path in visible_paths:
                continue
            res = dispatch.execute(action.tool, {PATH_KEY: action.path}, host=host)
            if not res or res[0].status != "refused":
                out.append(f"hidden action {action.path!r} was not refused")
            elif action.doc.summary and action.doc.summary in str(res[0].payload or ""):
                out.append(f"hidden action {action.path!r} refusal leaked docstring")
    out.extend(_check_hidden_searchers(dispatch, view, host))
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
    entered = False
    with _enter_host(make_host) as host:

        def spy_run(bound: Bound) -> Outcome:
            nonlocal entered
            entered = True
            return host.run(bound)

        res = dispatch.execute(
            rtool, rargs, host=Host(host.visible, host.authorize, spy_run)
        )
    path = rargs.get(PATH_KEY)
    if not entered:
        return [f"harmless read {path!r} never reached host.run"]
    if len(res) != 1 or res[0].status != "read":
        status = res[0].status if res else "empty"
        err = res[0].error if res else None
        return [
            f"harmless read {path!r} did not complete as read in host.run ({status}/{err})"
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
                    f"write batch preflight on {wtool} did not hold writes on invalid batch item"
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
        if not isinstance(host, Host):
            raise AssertionError("make_host must supply a Host with callable hooks")
        hooks = (host.visible, host.authorize, host.run)
        if not all(callable(fn) for fn in hooks):
            raise AssertionError("make_host must supply a Host with callable hooks")
        if any(inspect.iscoroutinefunction(fn) for fn in hooks):
            raise AssertionError(
                "assert_host_contract requires synchronous Host callbacks"
            )
        problems.extend(_check_hidden_surface(dispatch, host))
    problems.extend(_check_execution(dispatch, make_host))
    if problems:
        raise AssertionError("\n".join(problems))
