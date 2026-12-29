"""The inventory shared by local readers and a host's trusted publisher."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from mcp_dispatch._resources import Root, validate

KIND = "package-file"
GET_PATH = KIND + "/get"


@dataclass(frozen=True)
class PackageFiles:
    """A plugin's public directory. Select files or subtrees (trailing slash)
    for the host's index. Relative roots start beside the declaring class.
    An empty string selects the entire directory.
    """

    root: Path
    indexed: tuple[str, ...] = ()


def _owner(package: str) -> None:
    if not isinstance(package, str) or not re.fullmatch("[a-z][a-z0-9_-]*", package):
        raise ValueError("use a registered package name")


def _select(files: tuple[str, ...], selectors: tuple[str, ...]) -> frozenset[str]:
    chosen: set[str] = set()
    if not isinstance(selectors, tuple):
        raise ValueError("supply indexed paths as a tuple")
    for path in selectors:
        if path != "":
            if not isinstance(path, str):
                raise ValueError("use strings for indexed paths")
            validate(path.removesuffix("/"))
        if path == "" or path.endswith("/"):
            matches = [f for f in files if f.startswith(path)]
        else:
            matches = [path] if path in files else []
        if not matches and path:
            raise ValueError(f"restore or remove missing selector {path!r}")
        chosen.update(matches)
    return frozenset(chosen)


@dataclass(frozen=True)
class _Source:
    root: Root
    files: tuple[str, ...]
    selected: frozenset[str]

    def collect(self) -> dict[str, str]:
        if self.root.files() != self.files:
            raise OSError("file inventory changed, register the complete package again")
        return {
            key: self.root.read(key).decode("utf-8") for key in sorted(self.selected)
        }


class FileDirectory:
    """Read files by qualified name. Use Registry.files for the current view."""

    def __init__(self, load: Callable[[str | None], None]) -> None:
        self._load = load
        self._sources: dict[str, _Source] = {}
        self._visible: Callable[[str], bool] | None = None
        self._errors: list[str] = []

    def _scope(self, visible: Callable[[str], bool]) -> FileDirectory:
        view = FileDirectory(self._load)
        view._sources = self._sources
        view._visible = visible
        return view

    def _register(
        self, package: str, declaration: PackageFiles, skills: Path | None
    ) -> None:
        root = Root.at(declaration.root)
        if skills is not None:
            guides = skills.resolve()
            if guides.is_relative_to(root.path) or root.path.is_relative_to(guides):
                raise ValueError(
                    "keep skills and package files in separate directories"
                )
        files = root.files()
        selected = _select(files, declaration.indexed)
        self._sources[package] = _Source(root, files, selected)

    def names(self, package: str | None = None, prefix: str = "") -> tuple[str, ...]:
        """List permitted names.

        When ``package`` is given, ``prefix`` matches relative to ``package/``.
        When ``package`` is None, ``prefix`` matches the full ``<package>/<path>`` name.
        """
        if package is not None:
            _owner(package)
        if prefix != "":
            validate(prefix.removesuffix("/") if isinstance(prefix, str) else prefix)
        self._load(package)
        start = prefix if package is None else f"{package}/{prefix}"
        return tuple(
            sorted(
                name
                for key, source in self._sources.copy().items()
                if package is None or package == key
                for relative in source.files
                if (name := f"{key}/{relative}").startswith(start)
                and (self._visible is None or self._visible(name))
            )
        )

    def _indexed(self, name: str) -> bool:
        owner, _, relative = name.partition("/")
        return relative in self._sources[owner].selected

    def read_bytes(self, name: str) -> bytes:
        """Read an exact listed name, including non-text files."""
        validate(name)
        owner, sep, relative = name.partition("/")
        _owner(owner)
        if not sep:
            raise ValueError("use package/filename")
        if self._visible is not None and not self._visible(name):
            raise FileNotFoundError(name)
        self._load(owner)
        source = self._sources.get(owner)
        if source is None or relative not in source.files:
            raise FileNotFoundError(name)
        return source.root.read(relative)

    def read_text(self, name: str) -> str:
        """Read UTF-8 without changing newlines or removing a header."""
        return self.read_bytes(name).decode("utf-8")

    def snapshot(self, package: str) -> Mapping[str, str]:
        """Read a complete, stable selection for a trusted host publication."""
        if self._visible is not None:
            raise PermissionError("publish only from an administrative registry")
        _owner(package)
        self._load(package)
        source = self._sources.get(package)
        if source is None:
            raise FileNotFoundError(package)
        contents = source.collect()
        if source.collect() != contents or source.root.files() != source.files:
            raise OSError("package files changed during publication")
        return MappingProxyType({f"{package}/{k}": v for k, v in contents.items()})
