"""The command line: the guide, the check, help and calls.

    mcp-dispatch guide            how to write a plugin (for the assistant that does)
    mcp-dispatch guide host       how to set up a host
    mcp-dispatch check            is everything an assistant will read in order?
    mcp-dispatch help notes/add   help in terminal tables
    mcp-dispatch help --exact notes/add   what "notes/add?" answers
    mcp-dispatch call create notes/add text="buy milk"     make the call

``check``, ``help`` and ``call`` look at the plugins installed
under the entry point group, with the standard tools. A project that is a
host of its own says where its ``Dispatch`` is, in ``pyproject.toml``::

    [tool.mcp-dispatch]
    host = "my_package.host:dispatch"     # a Dispatch, or a function returning one
    group = "my_host.plugins"             # without a host: another entry point group
    call = "my_package.host:store"        # optional: what an action gets as `call`

``call`` names a function without arguments, called once for every call
that is made. What it returns is handed to the action; if it is a context
manager, it is entered for that one call and left after it, so that a host
can open its transaction there, commit it, and roll it back when the action
refuses. Left out, actions get ``None``.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import shutil
import sys
import tomllib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from mcp_dispatch import check as checks
from mcp_dispatch import command
from mcp_dispatch.dispatch import Dispatch
from mcp_dispatch.errors import DispatchError, PluginError
from mcp_dispatch.registry import GROUP, Bound

GUIDES = ("plugin", "host")


def guide(name: str = "plugin") -> str:
    """The text of a guide that ships in the package."""
    folder = resources.files("mcp_dispatch") / "agent_instructions"
    return (folder / f"{name}.md").read_text(encoding="utf-8")


def settings(directory: Path | None = None) -> dict[str, Any]:
    """``[tool.mcp-dispatch]`` of the ``pyproject.toml`` in ``directory``."""
    file = (directory or Path.cwd()) / "pyproject.toml"
    if not file.is_file():
        return {}
    found = tomllib.loads(file.read_text(encoding="utf-8"))
    return dict(found.get("tool", {}).get("mcp-dispatch", {}))


class HostError(Exception):
    """The host a project names cannot be had: the message says why."""


#: settings of ``[tool.mcp-dispatch]`` that were read once and are refused
#: now, each with what to do: one that was ignored would look as if it held
GONE = {
    "contract": "the paths and their arguments are no longer pinned in a file:"
    " the tests that call the actions say what holds. Take the line out, and"
    " delete the file it names",
}


def gone(found: dict[str, Any]) -> list[str]:
    """What to say of the settings that are no longer read."""
    return [
        f"`{key}` under [tool.mcp-dispatch] in pyproject.toml is not read any"
        f" more: {why}"
        for key, why in GONE.items()
        if key in found
    ]


@contextmanager
def _quiet() -> Iterator[None]:
    """While the check runs, what the library would log is not printed: a
    skill that is left out, a plugin that cannot be loaded. The check prints
    each as a problem."""
    log = logging.getLogger("mcp_dispatch")
    before = log.level
    log.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        log.setLevel(before)


def load(host: str | None, group: str) -> Dispatch:
    """The host to look at: the one a project names, or the standard tools
    with every plugin installed under ``group``. No plugin is loaded here: it
    is when it is first used. ``PluginError`` for an entry point that cannot
    be taken, ``HostError`` for a host that cannot be had."""
    if host is None:
        dispatch = Dispatch(group=group)
        dispatch.find_plugins()
        return dispatch
    module, _, name = host.partition(":")
    if not module or not name:
        raise HostError(
            f'host is "<module>:<name>", e.g. "my_package.host:dispatch"; got {host!r}'
        )
    try:
        imported = importlib.import_module(module)
        if not hasattr(imported, name):
            raise HostError(
                f"the host {host} cannot be loaded: the module {module!r}"
                f" has no {name!r}"
            )
        found = getattr(imported, name)
        if not isinstance(found, Dispatch) and callable(found):
            found = found()
    except (PluginError, HostError):
        raise
    except Exception as exc:
        raise HostError(
            f"the host {host} cannot be loaded: {type(exc).__name__}: {exc}"
        ) from exc
    if not isinstance(found, Dispatch):
        raise HostError(f"{host} is not a Dispatch, nor a function that returns one")
    return found


def _named(spec: str, what: str) -> Any:
    """The object ``<module>:<name>`` names; ``HostError`` when there is none."""
    module, _, name = spec.partition(":")
    if not module or not name:
        raise HostError(f'{what} is "<module>:<name>"; got {spec!r}')
    try:
        return getattr(importlib.import_module(module), name)
    except Exception as exc:
        raise HostError(
            f"{what} {spec} cannot be loaded: {type(exc).__name__}: {exc}"
        ) from exc


def _runner(made: str | None) -> command.Run:
    make = _named(made, "call") if made else None

    def run(bound: Bound) -> str:
        """One call with what the host hands to it; inside its context, if
        that is one, so that a refusal passes through it on the way out."""
        if make is None:
            return bound.run(None)
        try:
            handed = make()
        except Exception as exc:
            raise HostError(
                f"call {made} cannot be made: {type(exc).__name__}: {exc}"
            ) from exc
        if hasattr(handed, "__enter__") and hasattr(handed, "__exit__"):
            with handed as inside:
                return bound.run(inside)
        return bound.run(handed)

    return run


def call(dispatch: Dispatch, tool: str, words: Sequence[str], made: str | None) -> int:
    """Make one call from the words of a command line and print its answer.
    Returns 0 when it went well, 1 when it was refused, 2 when the words
    are no call."""
    try:
        arguments = command.arguments(words)
    except DispatchError as exc:
        print(exc.render(), file=sys.stderr)
        return 2
    if tool not in dispatch.registry.tools:
        print(
            f"this host has no tool {tool!r}; its tools are "
            + ", ".join(dispatch.registry.tools),
            file=sys.stderr,
        )
        return 2
    run = _runner(made)
    try:
        said, well = command.outcome(dispatch.registry, tool, arguments, run)
    except HostError:
        raise
    except Exception as exc:
        # what an action raised that is no refusal of its own
        print(f"the call failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        if not made:
            print(
                "hint: the action got `None` as `call`. A host says what its"
                ' actions get: call = "<module>:<name>" under [tool.mcp-dispatch]'
                " in pyproject.toml, or --call",
                file=sys.stderr,
            )
        return 1
    print(said)
    return 0 if well else 1


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-dispatch",
        description="A few tools, paths behind them, plugins that publish"
        " actions and skills. An assistant that builds on it starts with:"
        " mcp-dispatch guide",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("guide", help="how to build on mcp-dispatch")
    one.add_argument("which", nargs="?", default="plugin", choices=GUIDES)
    for name, text in (
        ("check", "report everything that is wrong with what an assistant reads"),
        ("help", "show help for a path"),
    ):
        one = sub.add_parser(name, help=text)
        one.add_argument("--host", help='"<module>:<name>" of a Dispatch')
        one.add_argument("--group", help=f"the entry point group (default {GROUP})")
        if name == "help":
            one.add_argument("path", nargs="?", default="")
            one.add_argument(
                "--exact",
                action="store_true",
                help="print what a path ending in ? answers",
            )
    one = sub.add_parser(
        "call",
        help="make a call as an assistant would: <tool> [<path>] [<key>=<value> ...]",
    )
    one.add_argument("--host", help='"<module>:<name>" of a Dispatch')
    one.add_argument("--group", help=f"the entry point group (default {GROUP})")
    one.add_argument(
        "--call", help='"<module>:<name>" of a function: what actions get as `call`'
    )
    one.add_argument("tool", help="the tool the call goes through, e.g. get")
    one.add_argument(
        "words",
        nargs="*",
        help="the path and key=value arguments, or the call's JSON object",
    )
    return parser


def _check(dispatch: Dispatch) -> int:
    with _quiet():
        # the check is where every plugin is loaded, whatever was used so far
        registry = dispatch.registry
        if not checks.plugins(registry) and not registry.unavailable:
            print(checks.nothing_found(dispatch))
            return 1
        wrong = checks.problems(dispatch)
    for line in wrong:
        print(line)
    if wrong:
        print(f"{len(wrong)} to fix; `mcp-dispatch guide` says how each is meant")
        return 1
    print(checks.summary(dispatch))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "guide":
        print(guide(args.which))
        return 0

    found = settings()
    stale = gone(found)
    if stale:
        print("\n".join(stale), file=sys.stderr)
        return 1
    try:
        dispatch = load(
            args.host or found.get("host"), args.group or found.get("group") or GROUP
        )
    except (PluginError, HostError) as exc:
        # each says what cannot be loaded and why
        print(exc, file=sys.stderr)
        return 1
    if args.command == "help":
        try:
            path = args.path.rstrip("?")
            if args.exact:
                print(dispatch.registry.help(path))
            else:
                width = shutil.get_terminal_size(fallback=(100, 24)).columns
                print(dispatch.registry.terminal_help(path, width))
        except DispatchError as exc:
            print(exc.render(), file=sys.stderr)
            return 1
        return 0
    if args.command == "call":
        try:
            return call(dispatch, args.tool, args.words, args.call or found.get("call"))
        except HostError as exc:
            print(exc, file=sys.stderr)
            return 1
    return _check(dispatch)


if __name__ == "__main__":
    raise SystemExit(main())
