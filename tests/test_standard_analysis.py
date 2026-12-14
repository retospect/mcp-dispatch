"""Read real coverage databases without trusting candidate configuration."""

from pathlib import Path

import pytest
from coverage import CoverageData

from mcp_dispatch.standard import _analysis
from mcp_dispatch.standard._analysis import analyze
from mcp_dispatch.standard._coverage import Coverage

NAME = "src/demo/example.py"
FIRST = "tests/test_alpha.py::test_true[beta]"
SECOND = "tests/test_alpha.py::test_false"
TEXT = """\
def choose(value):
    if value:  # pragma: no branch
        return 1
    return 0  # pragma: no cover
"""
LINES = frozenset(range(1, 5))
BRANCHES = frozenset({(2, 3), (2, 4)})


@pytest.fixture
def source(tmp_path: Path) -> Path:
    """An installed source can live somewhere other than its project path."""
    file = tmp_path / "package" / "example.py"
    file.parent.mkdir()
    file.write_text(TEXT, encoding="utf-8")
    return file.resolve()


def _touch(output: Path, *files: Path) -> Path:
    data = CoverageData(basename=str(output))
    data.add_arcs({})
    data.touch_files([str(path) for path in files])
    data.write()
    return output


def _evidence(output: Path, file: Path, test: str, dest: int) -> Path:
    data = CoverageData(basename=str(output))
    data.add_arcs({str(file): [(-1, 1), (1, -1)]})
    data.set_context(test)
    data.add_arcs({str(file): [(-1, 2), (2, dest), (dest, -1)]})
    data.write()
    return output


def test_candidate_exclusions_cannot_hide_missing_exits(
    tmp_path: Path, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ignore local config, partial branch directives and line pragmas."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".coveragerc").write_text(
        "[report]\nexclude_lines = return 0\n", encoding="utf-8"
    )
    db = _evidence(tmp_path / "run", source, FIRST, 3)
    out = tmp_path / "scratch"
    result = analyze((db,), {NAME: source}, out)
    assert not result.incomplete
    assert result.coverage == {
        NAME: Coverage(LINES, LINES - {4}, BRANCHES, frozenset({(2, 3)}))
    }
    assert result.contexts == {NAME: {2: (FIRST,), 3: (FIRST,)}}
    assert not list(out.iterdir())


def test_retry_data_unions_arcs_and_test_ids(tmp_path: Path, source: Path) -> None:
    """Only nonempty execution contexts can select tests for mutation."""
    first = _evidence(tmp_path / "run", source, FIRST, 3)
    retry = _evidence(tmp_path / "retry", source, SECOND, 4)
    result = analyze((first, retry), {NAME: source}, tmp_path)
    assert not result.incomplete
    assert result.coverage == {NAME: Coverage(LINES, LINES, BRANCHES, BRANCHES)}
    assert result.contexts == {NAME: {2: (SECOND, FIRST), 3: (FIRST,), 4: (SECOND,)}}


def test_untouched_sources_still_contribute_possible_lines_and_exits(
    tmp_path: Path, source: Path
) -> None:
    """An empty module has no executable sites, a missed function has four."""
    empty = tmp_path / "empty.py"
    empty.write_text('"""Documentation."""\n', encoding="utf-8")
    db = _touch(tmp_path / "run", source, empty)
    result = analyze((db,), {NAME: source, "empty.py": empty}, tmp_path)
    assert not result.incomplete
    assert result.coverage == {
        NAME: Coverage(LINES, frozenset(), BRANCHES),
        "empty.py": Coverage(frozenset(), frozenset()),
    }
    assert result.contexts == {NAME: {}, "empty.py": {}}


def test_missing_and_unexpected_inventory_entries_are_both_flagged(
    tmp_path: Path, source: Path
) -> None:
    """Ignore the unowned path without looking up its contents."""
    db = _touch(tmp_path / "run", tmp_path / "outside.py")
    result = analyze((db,), {NAME: source}, tmp_path)
    assert not result.coverage
    assert not result.contexts
    assert "outside.py" in result.incomplete[0]
    assert NAME in result.incomplete[1]


def test_an_inventory_needs_unambiguous_project_and_disk_paths(
    tmp_path: Path, source: Path
) -> None:
    """Reject relative source paths, missing files and repeated identities."""
    other = tmp_path / "alias.py"
    other.hardlink_to(source)
    files = {
        NAME: source,
        "alias.py": other,
        "typo.py": Path("relative.py"),
        "../unsafe.py": source,
        "missing.py": tmp_path / "missing.py",
    }
    result = analyze((), files, tmp_path)
    assert not result.coverage
    assert len(result.incomplete) == 5
    assert all(any(name in msg for msg in result.incomplete) for name in files)


def test_incomplete_databases_leave_valid_evidence_available(
    tmp_path: Path, source: Path
) -> None:
    """A missing shard or one without branch evidence cannot be treated as complete."""
    valid = _evidence(tmp_path / "valid", source, FIRST, 3)
    corrupt = tmp_path / "corrupt"
    corrupt.write_bytes(b"not coverage data")
    lines = tmp_path / "lines"
    data = CoverageData(basename=str(lines))
    data.add_lines({str(source): [4]})
    data.write()
    absent = tmp_path / "absent"
    result = analyze((absent, corrupt, lines, valid, valid), {NAME: source}, tmp_path)
    assert result.coverage[NAME].executed == LINES - {4}
    assert [issue.split()[0] for issue in result.incomplete] == [
        "absent",
        "corrupt",
        "lines",
        "valid",
    ]


def test_custom_tracers_cannot_replace_the_python_reporter(
    tmp_path: Path, source: Path
) -> None:
    """A database may name a tracer unavailable to the controller."""
    path = tmp_path / "run"
    data = CoverageData(basename=str(path))
    data.add_arcs({str(source): [(-1, 1)]})
    data.add_file_tracers({str(source): "candidate.plugin"})
    data.write()
    result = analyze((path,), {NAME: source}, tmp_path)
    assert not result.coverage
    assert result.incomplete


def test_sources_can_have_an_alias_but_not_two_observations_per_database(
    tmp_path: Path, source: Path
) -> None:
    """Accept a canonical path even when a temporary directory has an alias."""
    link = tmp_path / "alias"
    link.symlink_to(source.parent, target_is_directory=True)
    file = link / source.name
    one = _touch(tmp_path / "one", source)
    both = _touch(tmp_path / "both", source, file)
    assert not analyze((one,), {NAME: file}, tmp_path).incomplete
    assert analyze((both,), {NAME: file}, tmp_path).incomplete


def test_invalid_python_is_incomplete(tmp_path: Path, source: Path) -> None:
    """The estimator cannot silently discard an unreadable module."""
    source.write_text("invalid = (", encoding="utf-8")
    db = _touch(tmp_path / "run", source)
    result = analyze((db,), {NAME: source}, tmp_path)
    assert not result.coverage
    assert NAME in result.incomplete[0]


def test_source_missing_from_the_final_report_is_incomplete(
    tmp_path: Path, source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing branch report cannot establish an empty denominator."""
    monkeypatch.setattr(_analysis, "_branches", lambda *args: {})
    db = _touch(tmp_path / "run", source)
    result = analyze((db,), {NAME: source}, tmp_path)
    assert not result.coverage
    assert NAME in result.incomplete[0]
