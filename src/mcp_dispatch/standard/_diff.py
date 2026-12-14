"""Measure churn and changed head lines from two immutable inputs."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType

from ._inputs import Snapshot, git

PROSE_FILES = ("*.md",)
_HUNK = re.compile(rb"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)


@dataclass(frozen=True)
class Delta:
    """The report summary and the new line numbers for source and test checks."""

    changed: Mapping[str, int | bool | tuple[str, ...]]
    lines: Mapping[str, frozenset[int]]


def _count(content: bytes) -> int:
    return content.count(b"\n") + int(bool(content) and not content.endswith(b"\n"))


def _measure(old: bytes, new: bytes) -> tuple[int, frozenset[int]]:
    if not old or not new:
        added = _count(new)
        return _count(old) + added, frozenset(range(1, added + 1))
    # Only controlled names and the two byte streams enter this temporary tree.
    with TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "old").write_bytes(old)
        (root / "new").write_bytes(new)
        patch = git(
            root,
            "diff",
            "--no-index",
            "--no-renames",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--text",
            "--unified=0",
            "--",
            "old",
            "new",
            allowed=(1,),
        )
    total = 0
    lines: set[int] = set()
    for removed, start, added_count in _HUNK.findall(patch):
        added = int(added_count or b"1")
        total += int(removed or b"1") + added
        lines.update(range(int(start), int(start) + added))
    if not total:
        raise RuntimeError("No Git diff hunks for changed inputs")
    return total, frozenset(lines)


def _prose(name: str, shipped: frozenset[str]) -> bool:
    return name not in shipped and any(fnmatchcase(name, p) for p in PROSE_FILES)


def compare(
    before: Snapshot,
    after: Snapshot,
    *,
    shipped: frozenset[str],
    sources: frozenset[str],
) -> Delta:
    """Pass source and shipped paths from both views, including generated inputs.

    Include uncertain paths in shipped. A failed read cannot certify a text shortcut.
    """
    left, right = before.files, after.files
    files = tuple(
        name
        for name in sorted(left.keys() | right.keys())
        if left.get(name) != right.get(name)
    )
    lines = {}
    source_lines = test_lines = 0
    for name in files:
        test = name.startswith("tests/") and name.endswith(".py")
        if not test and name not in sources:
            continue
        cost, lines[name] = _measure(left.get(name, b""), right.get(name, b""))
        if test:
            test_lines += cost
        else:
            source_lines += cost
    prose_only = (
        bool(files)
        and not before.breaches
        and not after.breaches
        and all(_prose(name, shipped) for name in files)
    )
    changed: dict[str, int | bool | tuple[str, ...]] = {
        "source_lines": source_lines,
        "test_lines": test_lines,
        "files": files,
        "prose_only": prose_only,
    }
    return Delta(MappingProxyType(changed), MappingProxyType(lines))
