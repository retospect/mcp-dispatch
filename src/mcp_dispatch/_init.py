"""Plan the whole initialization and publish new files without replacing a path."""

import os
import stat
import sys
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from . import _scaffold

_DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW
_REQUIRED = {"LICENSE": "Supply the owner's licence.", "uv.lock": "Run uv lock."}


@dataclass(frozen=True)
class Plan:
    root: Path
    name: str
    existing: bool
    files: dict[str, str]
    before: dict[str, str | None]
    conflicts: dict[str, str]


def _writable(parent: int) -> None:
    if not os.access(".", os.W_OK | os.X_OK, dir_fd=parent):
        raise PermissionError(
            "Grant permission to create files in the parent directory."
        )


@contextmanager
def _parent(root: int, path: str, *, create: bool) -> Iterator[int | None]:
    """Descend by directory descriptor, refusing links even after preflight."""
    current = root
    with ExitStack() as stack:
        for part in Path(path).parts[:-1]:
            try:
                child = os.open(part, _DIRECTORY, dir_fd=current)
            except FileNotFoundError:
                _writable(current)
                if not create:
                    yield None
                    return
                os.mkdir(part, dir_fd=current)
                child = os.open(part, _DIRECTORY, dir_fd=current)
            stack.callback(os.close, child)
            current = child
        yield current


def _read(root: int, path: str) -> str | None:
    with _parent(root, path, create=False) as parent:
        if parent is None:
            return None
        name = Path(path).name
        try:
            info = os.stat(name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            _writable(parent)
            return None
        if not stat.S_ISREG(info.st_mode):
            raise OSError("Use a regular file, without a symlink.")
        handle = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
        )
        with os.fdopen(handle, encoding="utf-8") as stream:
            return stream.read()


def _inspect(root: int, result: Plan) -> None:
    for path in (*result.files, *_REQUIRED):
        try:
            current = _read(root, path)
            result.before[path] = current
            if current is None or path not in result.files:
                continue
            patch = _scaffold.patch(path, current, result.files[path])
            if patch:
                result.conflicts[path] = (
                    "Merge the required changes manually and keep local settings.\n"
                    + patch
                )
        except (OSError, UnicodeError) as exc:
            result.conflicts[path] = f"Check permissions and remove links. {exc}"


def plan(root: Path, name: str, existing: bool) -> Plan:
    """Gather all intended contents and observed inputs before creating anything."""
    if not existing:
        templates = _scaffold.templates(name)
        result = Plan(root, name, False, templates, {}, {})
        if root.is_symlink() or root.exists():
            result.conflicts[name] = (
                "Choose a new directory or run init --existing inside it."
            )
        elif not os.access(root.parent, os.W_OK | os.X_OK):
            result.conflicts[name] = "Grant permission to create the project directory."
        return result
    handle = os.open(root, _DIRECTORY)
    try:
        try:
            text = _read(handle, _scaffold.PROJECT)
            name = _scaffold.name_from(text or "", root.name)
        except (OSError, ValueError) as exc:
            return Plan(
                root,
                name,
                True,
                {},
                {},
                {_scaffold.PROJECT: f"Repair the manifest. {exc}"},
            )
        result = Plan(root, name, True, _scaffold.templates(name), {}, {})
        _inspect(handle, result)
        return result
    finally:
        os.close(handle)


def _create(root: int, path: str, text: str) -> None:
    """Publish a complete file exclusively, even if a destination appeared meanwhile."""
    with _parent(root, path, create=True) as parent:
        assert parent is not None
        temporary = ".mcp-dispatch-" + uuid4().hex
        handle = os.open(
            temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666, dir_fd=parent
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(text)
            os.link(
                temporary,
                Path(path).name,
                src_dir_fd=parent,
                dst_dir_fd=parent,
                follow_symlinks=False,
            )
        finally:
            os.unlink(temporary, dir_fd=parent)


def _pending(result: Plan) -> list[str]:
    todo = []
    for path in result.files:
        if path not in result.conflicts:
            if result.before.get(path) is None:
                todo.append(path)
            else:
                print("unchanged", path)
    return todo


def _remaining(todo: list[str]) -> None:
    for path in todo:
        print("remaining", path)


def apply(result: Plan) -> int:
    """Recheck the plan, then report every created, unchanged or outstanding path."""
    root = result.root
    todo = _pending(result)
    for path, message in result.conflicts.items():
        print(f"conflict {path}  {message}")
    if result.conflicts:
        _remaining(todo)
        return 1
    if plan(root, result.name, result.existing) != result:
        print("conflict  Inputs changed during planning. Run init again.")
        _remaining(todo)
        return 1
    try:
        if not result.existing:
            root.mkdir()
            print("created", root.name + "/")
        handle = os.open(root, _DIRECTORY)
        try:
            while todo:
                path = todo[0]
                _create(handle, path, result.files[path])
                print("created", path)
                todo.pop(0)
        finally:
            os.close(handle)
    except OSError as exc:
        print(
            f"Initialization interrupted. Repair the path and rerun init --existing. {exc}",
            file=sys.stderr,
        )
        _remaining(todo)
        return 2
    for path, action in _REQUIRED.items():
        if not result.before.get(path):
            print(f"required {path}  {action}")
    print("Select or initialize a Git worktree. See mcp-dispatch guide package.")
    return 0


def initialize(name: str | None = None, *, existing: bool = False) -> int:
    """Create a named subdirectory or use existing=True in the project root."""
    if existing != (name is None):
        raise ValueError("Supply either a distribution name or existing=True.")
    root = Path.cwd()
    if name is not None:
        _scaffold.package(name)
        root = root / name
    try:
        return apply(plan(root, name or root.name, existing))
    except OSError as exc:
        print(
            f"Cannot initialize {root}. Check directory permissions. {exc}",
            file=sys.stderr,
        )
        return 2
