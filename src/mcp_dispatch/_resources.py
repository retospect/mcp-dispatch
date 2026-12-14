"""Read installed resources relative to verified directory descriptors."""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from unicodedata import category


def validate(name: str) -> None:
    if (
        not isinstance(name, str)
        or "\\" in name
        or any(p in {"", ".", ".."} for p in name.split("/"))
        or any(category(ch) in {"Cc", "Cs"} for ch in name)
    ):
        raise ValueError("use a relative POSIX name without dot or empty segments")


@contextmanager
def _directory(parent: int | None, name: str) -> Iterator[int]:
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _members(fd: int, prefix: str = "") -> Iterator[str]:
    with os.scandir(fd) as entries:
        for entry in entries:
            name = prefix + entry.name
            validate(name)
            if entry.is_dir(follow_symlinks=False):
                with _directory(fd, entry.name) as child:
                    yield from _members(child, name + "/")
            elif entry.is_file(follow_symlinks=False):
                yield name
            else:
                raise OSError(f"replace {name!r} with a regular file")


def _bytes(fd: int, relative: str) -> bytes:
    name, slash, rest = relative.partition("/")
    if slash:
        with _directory(fd, name) as child:
            return _bytes(child, rest)
    if not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
        raise OSError("expected a regular file")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError("expected a regular file")
        return stream.read()


@dataclass(frozen=True)
class Root:
    path: Path
    device: int
    inode: int

    @classmethod
    def at(cls, path: Path) -> Root:
        absolute = path.absolute()
        path = absolute.parent.resolve(strict=True) / absolute.name
        with _directory(None, str(path)) as fd:
            info = os.fstat(fd)
        return cls(path, info.st_dev, info.st_ino)

    @contextmanager
    def _open(self) -> Iterator[int]:
        with _directory(None, str(self.path)) as fd:
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != (self.device, self.inode):
                raise OSError("resource directory changed")
            yield fd

    def files(self) -> tuple[str, ...]:
        with self._open() as fd:
            return tuple(sorted(_members(fd)))

    def guides(self) -> list[Path]:
        with self._open() as fd:
            return sorted(
                (self.path / name for name in os.listdir(fd) if name.endswith(".md")),
                key=lambda file: file.stem,
            )

    def read(self, relative: str) -> bytes:
        validate(relative)
        with self._open() as fd:
            return _bytes(fd, relative)


def guide_text(file: Path) -> str:
    return Root.at(file.parent).read(file.name).decode("utf-8")
