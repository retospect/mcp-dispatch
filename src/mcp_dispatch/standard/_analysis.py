"""Analyze candidate observations against the trusted source inventory."""

import json
import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from types import MappingProxyType

from coverage import Coverage as Reporter
from coverage import CoverageData
from coverage.exceptions import CoverageException

from ._coverage import Coverage
from ._inputs import _safe

type Contexts = Mapping[int, tuple[str, ...]]
type Arc = tuple[int, int]
type Identity = tuple[int, int]


@dataclass(frozen=True)
class Analysis:
    """One combined observation per source file, independent of temporary paths."""

    coverage: Mapping[str, Coverage]
    contexts: Mapping[str, Contexts]
    incomplete: tuple[str, ...]


def _identity(path: Path) -> Identity:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file: {path.name}")
    info = path.stat()
    return info.st_dev, info.st_ino


def _index(
    files: Mapping[str, Path], issues: list[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Only controller-provided paths or their canonical spellings may match."""
    groups: dict[Identity, list[str]] = defaultdict(list)
    for name, path in sorted(files.items()):
        if not (_safe(name) and name.endswith(".py") and path.is_absolute()):
            issues.append(f"{name} Provide a project path and an absolute source path.")
            continue
        try:
            groups[_identity(path)].append(name)
        except (OSError, ValueError):
            issues.append(f"{name} Restore the regular source file for analysis.")
    index = {}
    aliases = {}
    for group in groups.values():
        if len(group) > 1:
            issues.append(f"Map each file only once: {', '.join(group)}")
            continue
        name = group[0]
        real = str(files[name].resolve())
        index[real] = name
        aliases[real] = aliases[str(files[name])] = real
    return index, aliases


def _paths(
    fragment: CoverageData, aliases: Mapping[str, str], issues: list[str]
) -> dict[str, str]:
    """Never look up a path or load a file tracer named only by the candidate."""
    mapped = {}
    seen = set()
    for path in sorted(fragment.measured_files()):
        if path not in aliases:
            mapped[path] = path
            issues.append(f"Remove unexpected coverage path {path!r}.")
            continue
        if fragment.file_tracer(path):
            raise ValueError("Unexpected coverage tracer")
        mapped[path] = real = aliases[path]
        if real in seen:
            raise ValueError("Duplicate coverage path")
        seen.add(real)
    return mapped


def _merge(
    target: CoverageData,
    data: tuple[Path, ...],
    aliases: Mapping[str, str],
    issues: list[str],
) -> None:
    seen = set()
    if not data:
        issues.append("Restore missing coverage evidence.")
    for path in data:
        try:
            key = _identity(path)
            if key in seen:
                issues.append(f"{path.name} Supply each coverage database only once.")
                continue
            seen.add(key)
            fragment = CoverageData(basename=str(path))
            fragment.read()
            if not fragment.has_arcs():
                issues.append(f"{path.name} Collect coverage with branches enabled.")
                continue
            mapped = _paths(fragment, aliases, issues)
            target.update(fragment, map_path=mapped.__getitem__)
        except (CoverageException, OSError, sqlite3.Error, ValueError):
            issues.append(
                f"{path.name} Restore a readable branch coverage database with unique paths."
            )


def _branches(
    reporter: Reporter, files: list[str], scratch: Path
) -> dict[str, tuple[frozenset[Arc], frozenset[Arc]]]:
    """Retain actual exit coordinates, which line counts alone cannot express."""
    if not files:
        return {}
    output = scratch / "coverage.json"
    reporter.json_report(morfs=files, outfile=str(output))
    report = json.loads(output.read_text(encoding="utf-8"))
    branches = {}
    for filename, row in report["files"].items():
        taken = frozenset((a, b) for a, b in row["executed_branches"])
        missed = frozenset((a, b) for a, b in row["missing_branches"])
        branches[str(Path(filename).resolve())] = taken | missed, taken
    return branches


def _statements(
    reporter: Reporter, index: Mapping[str, str], issues: list[str]
) -> dict[str, tuple[frozenset[int], frozenset[int]]]:
    """Raw traces include module entries and other non-statement lines."""
    results = {}
    measured = reporter.get_data().measured_files()
    for path, name in index.items():
        if path not in measured:
            issues.append(f"{name} Include this file in the measured inventory.")
            continue
        try:
            _, statements, _, missing, _ = reporter.analysis2(path)
        except (CoverageException, OSError, UnicodeError):
            issues.append(f"{name} Supply readable Python source for analysis.")
            continue
        lines = frozenset(statements)
        results[path] = lines, lines.difference(missing)
    return results


def _contexts(data: CoverageData, path: str) -> Contexts:
    """Exclude the empty collection context from mutation test selection."""
    return MappingProxyType(
        {
            line: tuple(sorted(ids))
            for line, names in sorted(data.contexts_by_lineno(path).items())
            if (ids := set(names) - {""})
        }
    )


def analyze(
    data: tuple[Path, ...], files: Mapping[str, Path], scratch: Path
) -> Analysis:
    """Combine branch data without importing a project or reading its settings."""
    issues: list[str] = []
    index, aliases = _index(files, issues)
    scratch.mkdir(parents=True, exist_ok=True)
    # A disk target lets coverage detach each input database before the next.
    with TemporaryDirectory(dir=scratch) as temp:
        folder = Path(temp)
        reporter = Reporter(
            data_file=str(folder / ".coverage"), branch=True, config_file=False
        )
        reporter.clear_exclude()
        reporter.clear_exclude("partial")
        merged = reporter.get_data()
        merged.add_arcs({})
        _merge(merged, data, aliases, issues)
        lines = _statements(reporter, index, issues)
        branches = _branches(reporter, list(lines), folder)
        coverage = {}
        contexts = {}
        for path, (possible, executed) in lines.items():
            name = index[path]
            if path not in branches:
                issues.append(f"{name} Restore the coverage report for this source.")
                continue
            coverage[name] = Coverage(possible, executed, *branches[path])
            contexts[name] = _contexts(merged, path)
        return Analysis(
            MappingProxyType(coverage), MappingProxyType(contexts), tuple(issues)
        )
