"""Read a project's current files or historical blobs as data, without checkout."""

import os
import re
import stat
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from types import MappingProxyType

from ._records import Breach

_RELEASE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


@dataclass(frozen=True)
class Snapshot:
    """Paths are relative to the project. Only a historical tree has a revision."""

    files: Mapping[str, bytes]
    tracked: frozenset[str] | None
    revision: str | None
    breaches: tuple[Breach, ...]


def git(
    root: Path,
    *args: str,
    data: bytes = b"",
    allowed: tuple[int, ...] = (0,),
) -> bytes:
    """Read with no optional locks, external monitor, lazy fetch or replacements."""
    path = os.environ.get("PATH", os.defpath).split(os.pathsep)
    result = subprocess.run(
        [
            "git",
            "--no-replace-objects",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=" + os.devnull,
            *args,
        ],
        cwd=root,
        input=data,
        capture_output=True,
        env={
            "PATH": os.pathsep.join(p for p in path if os.path.isabs(p)),
            **(
                {"GIT_CEILING_DIRECTORIES": str(root.resolve().parent)}
                if "--no-index" in args
                else {}
            ),
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_ALLOW_PROTOCOL": "",
            "GIT_NO_LAZY_FETCH": "1",
            "LC_ALL": "C",
        },
    )
    if result.returncode not in allowed:
        raise subprocess.CalledProcessError(
            result.returncode, result.args, result.stdout, result.stderr
        )
    return result.stdout


def _worktree(root: Path) -> bool:
    if not root.is_dir():
        raise ValueError(f"Choose a project directory: {root}")
    try:
        return git(root, "rev-parse", "--is-inside-work-tree") == b"true\n"
    except subprocess.CalledProcessError as exc:
        if b"not a git repository" not in exc.stderr:
            raise
        return False


def _revision(root: Path, name: str) -> str:
    return (
        git(
            root,
            "rev-parse",
            "--quiet",
            "--verify",
            "--end-of-options",
            name + "^{commit}",
            allowed=(0, 1),
        )
        .decode("ascii")
        .strip()
    )


def _issue(name: str) -> Breach:
    return Breach(
        "form.layout",
        None,
        name,
        "",
        None,
        None,
        f"{name} Provide a readable regular file inside the project, without symlinks.",
    )


def _blob_batch(root: Path, blobs: Mapping[str, bytes]) -> dict[str, bytes]:
    """Use object IDs as input so any valid Git filename survives the batch."""
    data = b"".join(oid + b"\n" for oid in blobs.values())
    stream = BytesIO(git(root, "cat-file", "--batch", data=data))
    files = {}
    for name, oid in blobs.items():
        header = stream.readline().split()
        if len(header) != 3 or header[:2] != [oid, b"blob"]:
            raise RuntimeError(f"Git could not read the blob for {name}")
        files[name] = stream.read(int(header[2]))
        if stream.read(1) != b"\n":
            raise RuntimeError(f"Incomplete Git output for {name}")
    return files


def _historical(root: Path, revision: str) -> Snapshot:
    commit = _revision(root, revision) if revision else ""
    if not commit:
        raise ValueError(f"Choose a known Git commit: {revision!r}")
    entries = git(root, "ls-tree", "-rz", commit, "--", ".")
    blobs = {}
    issues = []
    tracked = set()
    for entry in entries.split(b"\0")[:-1]:
        meta, raw = entry.split(b"\t", 1)
        mode, _, oid = meta.split()
        name = os.fsdecode(raw)
        tracked.add(name)
        if mode in (b"100644", b"100755") and _safe(name):
            blobs[name] = oid
        else:
            issues.append(_issue(name))
    files = _blob_batch(root, blobs) if blobs else {}
    return Snapshot(MappingProxyType(files), frozenset(tracked), commit, tuple(issues))


def _safe(name: str) -> bool:
    return all(part not in ("", ".", "..", ".git") for part in name.split("/"))


def _disk_file(directory: int, name: str) -> bytes:
    """Anchor every component at its parent. A symlink may replace a tracked dir."""
    if not _safe(name):
        raise ValueError(name)
    *parents, leaf = name.split("/")
    parent = os.dup(directory)
    try:
        for component in parents:
            try:
                child = os.open(component, _DIRECTORY, dir_fd=parent)
            except NotADirectoryError as exc:
                mode = os.stat(component, dir_fd=parent, follow_symlinks=False).st_mode
                if stat.S_ISREG(mode):
                    raise FileNotFoundError(name) from exc
                raise
            os.close(parent)
            parent = child
        mode = os.stat(leaf, dir_fd=parent, follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            raise FileNotFoundError(name)
        if not stat.S_ISREG(mode):
            raise ValueError(name)
        fd = os.open(leaf, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError(name)
            return stream.read()
    finally:
        os.close(parent)


def _index(root: Path) -> tuple[frozenset[str], set[str], list[Breach]]:
    """Do not read submodule directories or silently accept unresolved conflicts."""
    entries = git(root, "ls-files", "-z", "--stage", "--", ".")
    tracked = set()
    invalid = set()
    for entry in entries.split(b"\0")[:-1]:
        meta, raw = entry.split(b"\t", 1)
        mode, _, stage = meta.split()
        name = os.fsdecode(raw)
        tracked.add(name)
        if stage != b"0" or mode == b"160000":
            invalid.add(name)
    other = git(root, "ls-files", "-z", "--others", "--exclude-standard", "--", ".")
    names = tracked.union(map(os.fsdecode, other.split(b"\0")[:-1])) - invalid
    return frozenset(tracked), names, [_issue(n) for n in sorted(invalid)]


def _plain(root: Path) -> Iterator[str]:
    """For a static snapshot without Git include all files, excluding Git internals."""

    def fail(error: OSError) -> None:
        raise error

    for folder, dirs, files, _ in os.fwalk(root, onerror=fail):
        if ".git" in dirs:
            dirs.remove(".git")
        links = [d for d in dirs if (Path(folder) / d).is_symlink()]
        for name in files + links:
            if name != ".git":
                yield (Path(folder) / name).relative_to(root).as_posix()


def snapshot(root: Path, revision: str | None = None) -> Snapshot:
    """Index membership includes staged additions even with further local edits."""
    repository = _worktree(root)
    if revision is not None:
        if not repository:
            raise ValueError(f"Choose a Git working tree for revision {revision!r}")
        return _historical(root, revision)
    if repository:
        tracked, names, issues = _index(root)
    else:
        tracked, names, issues = None, set(_plain(root)), []
    files = {}
    directory = os.open(root, _DIRECTORY)
    try:
        for name in sorted(names):
            try:
                files[name] = _disk_file(directory, name)
            except FileNotFoundError:
                # The index may still contain an unstaged deletion.
                continue
            except (OSError, ValueError):
                issues.append(_issue(name))
    finally:
        os.close(directory)
    return Snapshot(MappingProxyType(files), tracked, None, tuple(issues))


def release(root: Path) -> tuple[str, str] | None:
    """Choose the highest ancestral release strictly before this candidate."""
    if not _worktree(root) or not (head := _revision(root, "HEAD")):
        return None
    refs = git(
        root,
        "for-each-ref",
        "--merged=" + head,
        "--format=%(refname:strip=2)",
        "refs/tags/v*",
    )
    tags = [s for s in os.fsdecode(refs).split("\n") if _RELEASE.fullmatch(s)]
    for tag in sorted(
        tags, key=lambda s: tuple(map(int, s[1:].split("."))), reverse=True
    ):
        commit = _revision(root, "refs/tags/" + tag)
        if not commit:
            raise RuntimeError(f"Git release tag {tag} disappeared during inspection")
        if commit != head or snapshot(root).files != _historical(root, head).files:
            return tag[1:], commit
    return None
