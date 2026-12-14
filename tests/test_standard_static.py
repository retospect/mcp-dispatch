"""One report must keep development changes separate from release history."""

from dataclasses import replace

import pytest

from mcp_dispatch.standard import _inputs, _static
from mcp_dispatch.standard._diff import compare
from mcp_dispatch.standard._form import STATIC_TEST
from mcp_dispatch.standard._inputs import Snapshot
from mcp_dispatch.standard._tree import read

PATH = "src/demo/__init__.py"
INTRO = b'__all__ = ["current"]\ncurrent = 1\n'
MANIFEST = b"""[project]
name="demo"
version="1.0.0"
description="Example"
readme="README.md"
license="MIT"
license-files=["LICENSE"]
requires-python=">=3.12"
[dependency-groups]
dev=["mcp-dispatch[dev]>=1,<2"]
[tool.pytest.ini_options]
markers=["contract: external"]
[tool.mcp-dispatch.standard]
layers=[]
"""


def snapshot(**changes):
    files = {
        PATH: INTRO,
        "src/demo/py.typed": b"",
        "README.md": b"Demo",
        "LICENSE": b"MIT",
        "AGENTS.md": b"",
        "tests/test_standard.py": STATIC_TEST.encode(),
        "CHANGELOG.md": b"## 1.0.0\n",
        "pyproject.toml": MANIFEST,
        "uv.lock": b'[[package]]\nname="demo"\nversion="1.0.0"\n[[package]]\nname="mcp-dispatch"\nversion="1.2.0"\n',
    }
    files.update(changes)
    return Snapshot(files, frozenset(files), "abc", ())


def make(head, base=None, release=None):
    current = read(head)
    old = read(base) if base else None
    diff = (
        compare(base, head, sources=frozenset({PATH}), shipped=_static.shipped(current))
        if base
        else None
    )
    prior = ("1.0.0", read(release)) if release else None
    return _static.Comparison(current, old, diff, prior)


@pytest.fixture(autouse=True)
def no_process(monkeypatch):
    monkeypatch.setattr(_static, "ruff_sizes", lambda source: [])


def test_one_complete_static_result_is_repeatable_and_nested_fields_are_read_only():
    """The same exact inputs require no measurement or new release."""
    before = snapshot()
    data = make(before, before, before)
    report = _static.report(data, "dev")
    assert report == _static.report(data, "dev")
    assert not report.breaches
    assert report.bump == "none" and report.base == "abc"
    assert report.door_list == ('names:demo.current = "1"',)
    assert report.tests == () and report.evidence is None
    assert all(r["reason"] == "not measured" for r in report.skipped)
    for row in [report.units[0], report.doors, report.changed, report.skipped[0]]:
        with pytest.raises(TypeError):
            row["unknown"] = 1


def test_change_classification_uses_the_previous_release_even_after_the_merge():
    """An earlier removal is visible with an empty incremental diff."""
    after = snapshot(**{PATH: b"__all__=[]"})
    report = _static.report(make(after, after, snapshot()), "dev")
    assert report.bump == "major"
    assert report.doors == {"added": (), "changed": (), "removed": ()}
    assert [b.check for b in report.breaches] == ["form.upgrading"]


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({PATH: INTRO + b"__version__='1.0.0'\n"}, "none"),
        ({PATH: INTRO + b"# prose\n"}, "none"),
        ({"README.md": b"more"}, "none"),
        ({"src/demo/skills/use.md": b"shipped"}, "patch"),
        ({PATH: INTRO + b"_private=4"}, "patch"),
        ({PATH: b'__all__=["current","new"]\ncurrent=1\nnew=2'}, "minor"),
        ({PATH: INTRO.replace(b"1", b"2")}, "major"),
        ({PATH: b"__all__=list()"}, None),
    ],
)
def test_strongest_version_requirement_includes_packaged_markdown(changes, kind):
    """Distinguish version and formatting edits from functional changes and public rows."""
    after = snapshot(**changes)
    assert _static.report(make(after, release=snapshot()), "dev").bump == kind


def test_no_base_and_unavailable_index_are_explicit():
    """Skips do not create an inventory diff, release baseline or test evidence."""
    data = make(replace(snapshot(), tracked=None))
    report = _static.report(data, "dev")
    by_check = {row["check"]: row["reason"] for row in report.skipped}
    assert by_check["form.generated"] == "unreadable Git index"
    assert by_check["form.bump"] == "no release tag"
    assert by_check["report.doors"] == "no base"
    assert report.doors is report.changed is report.base is None


def test_a_staged_catalogue_cannot_hide_behind_an_untracked_worktree_deletion():
    """Membership comes from the index, while authored JSON test fixtures remain allowed."""
    before = snapshot(**{"tests/data/rules.json": b"{}"})
    extra = "src/mcp_dispatch/rules.json"
    result = _static.report(
        make(replace(before, tracked=before.tracked | {extra})), "dev"
    )
    assert [(b.check, b.file) for b in result.breaches] == [("form.generated", extra)]


def test_legacy_and_docstring_check_apply_to_the_same_diff():
    """The base's bad exports withhold only dependent comparisons."""
    before = snapshot(**{PATH: b"__all__=get_names()"})
    head = snapshot(**{"tests/test_first.py": b"def test_first(): pass"})
    result = _static.report(make(head, before, before), "dev")
    assert result.doors is None and result.door_list
    assert result.bump is None
    assert {issue.check for issue in result.breaches} == {"tests.docstring"}
    assert any(PATH in str(row["reason"]) for row in result.skipped)


_LEGACY = MANIFEST.split(b"[tool.mcp-dispatch.standard]")[0]
_METADATA = b'"""A pre-standard package."""\n__version__ = "1.0.0"\n'


@pytest.mark.parametrize("base", ["tagged", "other"])
def test_only_the_tagged_metadata_root_can_have_implicit_empty_exports(
    monkeypatch, tmp_path, base
):
    """Compare old plugins and submodules even when the import root had no API."""
    old = snapshot(
        **{
            PATH: _METADATA,
            "pyproject.toml": _LEGACY
            + b'[project.entry-points."mcp_dispatch.plugins"]\nentry="demo.api:Plugin"\n',
            "src/demo/api.py": b'__all__ = ["old"]\nold = 1\nclass Plugin: pass\n',
        }
    )

    def load(root, revision=None):
        return snapshot() if revision is None else replace(old, revision=revision)

    monkeypatch.setattr(_inputs, "snapshot", load)
    monkeypatch.setattr(_inputs, "release", lambda root: ("1.0.0", "tagged"))
    data = _static.compare(tmp_path, base)
    previous = data.previous[1]
    assert previous.roots == frozenset({"src/demo"})
    assert any("demo.api.old" in row for row in previous.inventory.rows)
    assert any("mcp_dispatch.plugins:entry" in row for row in previous.inventory.rows)
    assert _static.classification(previous, data.head) == "major"
    assert (data.base.inventory.rows is not None) == (base == "tagged")
    assert read(old).inventory.rows is None


@pytest.mark.parametrize(
    "extra", [b"public = 1", b"from .api import name", b"__all__ = dynamic()"]
)
def test_legacy_comparison_refuses_uncertain_exports(extra):
    """Any extra statement or a declared standard still requires the literal list."""
    old = snapshot(**{PATH: _METADATA + extra, "pyproject.toml": _LEGACY})
    assert read(old, prior_release=True).inventory.rows is None
    assert (
        read(snapshot(**{PATH: _METADATA}), prior_release=True).inventory.rows is None
    )
