"""Measure churn and locate changed executable candidates by physical line."""

from dataclasses import FrozenInstanceError
from types import MappingProxyType

import pytest

from mcp_dispatch.standard._diff import PROSE_FILES, compare
from mcp_dispatch.standard._inputs import Snapshot

pytestmark = pytest.mark.contract


def view(files: dict[str, bytes]) -> Snapshot:
    return Snapshot(MappingProxyType(files), frozenset(files), None, ())


def test_added_and_removed_lines_both_spend_the_budget() -> None:
    """Count all new lines, including an untracked file's unterminated last one."""
    before = view({"src/a.py": b"old\n" * 5, "README.md": b"old"})
    after = Snapshot(
        MappingProxyType(
            {
                "src/b.py": b"new\n" * 11 + b"last",
                "README.md": b"new",
                "tests/test_b.py": b"# new\n" * 30,
            }
        ),
        frozenset({"README.md"}),
        None,
        (),
    )
    delta = compare(
        before,
        after,
        shipped=frozenset(),
        sources=frozenset({"src/a.py", "src/b.py"}),
    )
    assert delta.changed == {
        "source_lines": 17,
        "test_lines": 30,
        "files": ("README.md", "src/a.py", "src/b.py", "tests/test_b.py"),
        "prose_only": False,
    }
    assert delta.lines["src/a.py"] == frozenset()
    assert delta.lines["src/b.py"] == frozenset(range(1, 13))
    assert delta.lines["tests/test_b.py"] == frozenset(range(1, 31))


def test_only_added_and_modified_head_lines_are_in_the_coverage_delta() -> None:
    """A replacement costs two lines, with just its new line measured for coverage."""
    src = "lib/π\t\n.py"
    test = "tests/sub/check.py"
    untouched = "lib/untouched.py"
    delta = compare(
        view(
            {src: b"one\ntwo\nthree\nfour\nfive\n", test: b"a\nb\n", untouched: b"ok"}
        ),
        view(
            {
                src: b"start\none\nchanged\nthree\nfive\n",
                test: b"a\nb",
                untouched: b"ok",
            }
        ),
        shipped=frozenset(),
        sources=frozenset({src, untouched}),
    )
    assert delta.changed["source_lines"] == 4
    assert delta.changed["test_lines"] == 2
    assert delta.changed["files"] == (src, test)
    assert delta.lines == {src: frozenset({1, 3}), test: frozenset({2})}
    with pytest.raises(TypeError):
        delta.changed["source_lines"] = 0
    with pytest.raises(TypeError):
        delta.lines[src] = frozenset()
    with pytest.raises(FrozenInstanceError):
        setattr(delta, "changed", {})


def test_a_moved_source_counts_both_paths_without_rename_detection() -> None:
    """Source membership must include deleted roots as well as added roots."""
    old, new = "src/a.py", "elsewhere/new.py"
    block = b"one\n\n# comment\n"
    delta = compare(
        view({old: block}),
        view({new: block}),
        sources=frozenset({old, new}),
        shipped=frozenset(),
    )
    assert delta.changed["source_lines"] == 6
    assert delta.lines[new] == {1, 2, 3}


def test_only_unshipped_markdown_is_prose() -> None:
    """The shipped set covers both endpoints, including generators and outputs."""
    assert PROSE_FILES == ("*.md",)
    guide = "guides/start.md"
    empty = view({})
    text = view({guide: b"changed"})
    for before, after in ((empty, text), (text, empty), (text, view({guide: b"v2"}))):
        for shipped in (frozenset(), frozenset({guide})):
            delta = compare(before, after, sources=frozenset(), shipped=shipped)
            assert delta.changed["prose_only"] == (not shipped)
    mixed = view({guide: b"x", "tests/data.bin": b"\x00"})
    assert not compare(empty, mixed, sources=frozenset(), shipped=frozenset()).changed[
        "prose_only"
    ]


def test_empty_files_and_non_python_data_do_not_cost_source_or_test_lines() -> None:
    """Changed paths remain visible even when no changed source lines exist."""
    result = compare(
        view({"lib/a.py": b"line\n", "tests/data.txt": b"a\n"}),
        view({"lib/a.py": b"", "tests/data.txt": b"b\n", "empty.py": b""}),
        sources=frozenset({"lib/a.py", "empty.py"}),
        shipped=frozenset(),
    )
    assert result.changed["files"] == ("empty.py", "lib/a.py", "tests/data.txt")
    assert result.changed["source_lines"] == 1
    assert result.changed["test_lines"] == 0
    assert not result.lines["lib/a.py"]
    assert not result.lines["empty.py"]


def test_unchanged_files_never_trigger_a_prose_shortcut() -> None:
    """An empty comparison has no paths or measured lines."""
    source = view({"README.md": b"same"})
    result = compare(source, source, sources=frozenset(), shipped=frozenset())
    assert result.changed == {
        "source_lines": 0,
        "test_lines": 0,
        "files": (),
        "prose_only": False,
    }
    assert not result.lines
