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
refuses. Left out, actions get None. For a scoped request, set request_host
to a zero-argument Host factory in place of call. It also governs terminal help.
"""

from __future__ import annotations

import argparse
import importlib
import logging
import shutil
import sys
import tomllib
from collections.abc import Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import Any, cast

from mcp_dispatch import (
    GROUP,
    Dispatch,
    DispatchError,
    Host,
    PluginError,
    command,
    local_host,
    tooling,
)
from mcp_dispatch import check as checks
from mcp_dispatch.tooling import GUIDES as GUIDES
from mcp_dispatch.tooling import guide as guide
from mcp_dispatch.tooling import rule as rule

__all__ = [
    "GONE",
    "GUIDES",
    "HostError",
    "call",
    "gone",
    "guide",
    "load",
    "main",
    "rule",
    "settings",
]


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


def _request(
    found: dict[str, Any], override: str | None, request_host: str | None = None
) -> Host:
    if request_host is not None or "request_host" in found:
        if "call" in found or override is not None:
            raise HostError("Use request_host alone. Remove call and --call.")
        spec = request_host if request_host is not None else found["request_host"]
        if not isinstance(spec, str):
            raise HostError('Set request_host to "<module>:<factory>".')
        try:
            host = _named(spec, "request_host")()
        except Exception as exc:
            raise HostError(f"Check the request_host factory {spec!r}.") from exc
        if not isinstance(host, Host) or not all(
            callable(fn) for fn in (host.visible, host.authorize, host.run)
        ):
            raise HostError(f"request_host {spec!r} must return a Host.")
        return host

    made = override if override is not None else found.get("call")
    if made is None:
        return local_host(lambda: nullcontext(None))
    if not isinstance(made, str):
        raise HostError('Set call to "<module>:<factory>".')
    make = _named(made, "call")

    def context() -> AbstractContextManager[Any]:
        supplied = make()
        if hasattr(supplied, "__enter__") and hasattr(supplied, "__exit__"):
            return cast(AbstractContextManager[Any], supplied)
        return nullcontext(supplied)

    return local_host(context)


def call(dispatch: Dispatch, tool: str, words: Sequence[str], host: Host) -> int:
    """Parse one command, execute it as a whole and print its decisions."""
    try:
        arguments = command.arguments(words)
    except DispatchError as exc:
        print(exc.render(), file=sys.stderr)
        return 2
    said, well = command.outcome(dispatch.registry, tool, arguments, host=host)
    print(said)
    return 0 if well else 1


def _help(dispatch: Dispatch, args: argparse.Namespace, host: Host) -> int:
    path = args.path.rstrip("?")
    try:
        width = shutil.get_terminal_size(fallback=(100, 24)).columns
        message = command.help_text(
            dispatch.registry, path, host=host, exact=args.exact, width=width
        )
    except DispatchError:
        raise
    except Exception as exc:
        raise HostError("Check the visibility policy for this request.") from exc
    print(message)
    return 0


def _development(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    one = sub.add_parser(
        "guide",
        help="read installed development guides or look up a rule",
        description="Use package to start a distribution, plugin for actions, host to mount "
        "plugins, spec for planning, testing for releases, or rule ID to explain a check.",
    )
    one.add_argument("which", nargs="?", default="plugin", choices=(*GUIDES, "rule"))
    one.add_argument(
        "id", nargs="?", metavar="ID", help="for rule only, e.g. size.function"
    )
    one = sub.add_parser(
        "init",
        help="create a distribution or complete the current one",
        description="Preview all conflicts before writing missing files. "
        "Read mcp-dispatch guide package for Git, licence, lock and first check.",
    )
    choice = one.add_mutually_exclusive_group(required=True)
    choice.add_argument(
        "name", metavar="NAME", nargs="?", help="new directory and distribution"
    )
    choice.add_argument(
        "--existing", action="store_true", help="complete the current root safely"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-dispatch",
        description="A few tools, paths behind them, plugins that publish"
        " actions and skills. An assistant that builds on it starts with:"
        " mcp-dispatch guide package",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    _development(sub)
    for name, text in (
        ("check", "report everything that is wrong with what an assistant reads"),
        ("help", "show help for a path"),
    ):
        one = sub.add_parser(name, help=text)
        one.add_argument("--host", help='"<module>:<name>" of a Dispatch')
        one.add_argument("--group", help=f"the entry point group (default {GROUP})")
        if name == "check":
            tooling.check_options(one, default_group=GROUP)
        if name == "help":
            one.add_argument(
                "--request-host",
                help='"<module>:<factory>" returning a scoped Host',
            )
            one.add_argument("path", nargs="?", default="")
            one.add_argument(
                "--exact",
                action="store_true",
                help="print what a path ending in ? answers",
            )
    _call_options(sub)
    return parser


def _call_options(sub: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    one = sub.add_parser(
        "call",
        help="make a call as an assistant would: <tool> [<path>] [<key>=<value> ...]",
    )
    one.add_argument("--host", help='"<module>:<name>" of a Dispatch')
    one.add_argument("--group", help=f"the entry point group (default {GROUP})")
    one.add_argument(
        "--call", help='"<module>:<name>" of a function: what actions get as `call`'
    )
    one.add_argument(
        "--request-host",
        help='"<module>:<factory>" returning a scoped Host',
    )
    one.add_argument("tool", help="the tool the call goes through, e.g. get")
    one.add_argument(
        "words",
        nargs="*",
        help="the path and key=value arguments, or the call's JSON object",
    )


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


def _guide(args: argparse.Namespace) -> int:
    if (args.which == "rule") != (args.id is not None):
        _parser().error("Use guide rule ID or guide TOPIC.")
    try:
        print(rule(args.id) if args.which == "rule" else guide(args.which))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


def _initialize(args: argparse.Namespace) -> int:
    try:
        return tooling.initialize(args.name, existing=args.existing)
    except ValueError as exc:
        _parser().error(str(exc))


def main(argv: Sequence[str] | None = None) -> int:
    """Run the ``mcp-dispatch`` command-line interface and return its exit code."""
    args = _parser().parse_args(argv)
    if args.command == "guide":
        return _guide(args)
    if args.command == "init":
        return _initialize(args)

    if args.command == "check":
        if args.mode:
            try:
                stale = gone(settings(args.root))
            except (OSError, tomllib.TOMLDecodeError):
                stale = []
            if stale:
                print("\n".join(stale), file=sys.stderr)
                return 1
            return tooling.check(args)
        if any((args.base, args.root, args.wheel, args.initial_release)):
            _parser().error("Choose check package or check release.")
    return _configured(args)


def _configured(args: argparse.Namespace) -> int:
    found = settings()
    stale = gone(found)
    if stale:
        print("\n".join(stale), file=sys.stderr)
        return 1
    host_spec = args.host or found.get("host")
    if args.group and host_spec:
        print(
            "--group cannot be used with a host: the host chooses its own plugins.",
            file=sys.stderr,
        )
        return 1
    try:
        dispatch = load(host_spec, args.group or found.get("group") or GROUP)
    except (PluginError, HostError) as exc:
        # each says what cannot be loaded and why
        print(exc, file=sys.stderr)
        return 1
    if args.command == "check":
        return _check(dispatch)
    try:
        host = _request(
            found,
            getattr(args, "call", None),
            getattr(args, "request_host", None),
        )
        if args.command == "help":
            return _help(dispatch, args, host)
        return call(dispatch, args.tool, args.words, host)
    except HostError as exc:
        print(exc, file=sys.stderr)
        return 1
    except DispatchError as exc:
        print(exc.render(), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
