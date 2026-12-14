"""Distribution-wide consistency, comparison-base pins and release baselines."""

import pytest

from mcp_dispatch.standard._form import Form, inspect
from mcp_dispatch.standard._version import bump, pin

ROOTS = frozenset({"src/my_app", "other/extra"})
PROJECT = "pyproject.toml"
NOTES = "docs/upgrading.md"


def _candidate(version: str) -> Form:
    return Form({"version": version}, {}, (), {})


def _pin(requirement: str) -> Form:
    group = f'[dependency-groups]\ndev = ["{requirement}"]' if requirement else ""
    data = f'[project]\nname = "library"\n{group}'.encode()
    return inspect({PROJECT: data}, ROOTS)


def test_a_development_pin_can_stay_or_rise_and_has_no_floor_before_adoption():
    """A comparison works from the declaration alone, without installing packages."""
    first = _pin("mcp-dispatch[dev]>=1.3,<2")
    second = _pin("mcp-dispatch[dev]~=2.0")
    assert pin(_pin(""), first) == []
    assert pin(first, _pin("mcp-dispatch[dev]==1.0.*")) == []
    assert pin(first, second) == []
    assert pin(_pin("mcp-dispatch[dev]>=2,<4"), first)
    (issue,) = pin(second, first)
    assert (issue.check, issue.file, issue.unit) == ("form.pin", PROJECT, None)
    assert "major 2" in issue.text


@pytest.mark.parametrize(
    "version",
    ["1.2", "1.2.3.4", "v1.2.3", "1.2.3rc1", "1.2.3+build", "1.-1.1", "1.2.3 "],
)
def test_the_project_version_has_exactly_three_numeric_fields(version):
    """Reject suffixes and nonnumeric components even for prerelease projects."""
    found = inspect({PROJECT: f'[project]\nversion="{version}"'.encode()}, ROOTS)
    assert any(b.file == PROJECT and b.check == "form.version" for b in found.breaches)


def test_compare_every_literal_and_the_first_release_heading():
    """Ignore computed values and unrelated modules, but check additional roots."""
    files = {
        PROJECT: b'[project]\nname="my-app"\nversion="1.2.3"',
        "uv.lock": b'[[package]]\nname="my-app"\nversion="0.1.0"',
        "CHANGELOG.md": b"# History\n## Unreleased\n## 0.1.0\n## v1.2.3",
        "src/my_app/__init__.py": b'__version__: str = "0.1.0"',
        "src/my_app/bad.py": b"invalid syntax",
        "src/my_app/a.py": b"__version__ = get_version()",
        "src/my_app/extra.py": b'__other__ = "0.1.0"',
        "src/my_app/b.py": b'class A:\n    __version__ = "0.1.0"',
        "other/extra/__init__.py": b'__version__ = alias = "0.1.0"',
        "other/extras/__init__.py": b'__version__ = "0.1.0"',
    }
    found = inspect(files, ROOTS)
    assert {b.file for b in found.breaches if b.check == "form.version"} == {
        "uv.lock",
        "CHANGELOG.md",
        "src/my_app/__init__.py",
        "other/extra/__init__.py",
    }
    files = {path: data.replace(b"0.1.0", b"1.2.3") for path, data in files.items()}
    files["CHANGELOG.md"] = b"# Changelog\n```\n## v2.0.0\n```\n## v1.2.3 (November)"
    assert not any(b.check == "form.version" for b in inspect(files, ROOTS).breaches)


def test_the_lock_and_the_changelog_must_each_name_the_release():
    """A lockfile for another distribution does not establish version identity."""
    files = {
        PROJECT: b'[project]\nname="my-app"\nversion="1.2.3"',
        "uv.lock": b'[[package]]\nname="other"\nversion="1.2.3"',
        "CHANGELOG.md": b"Release 1.2.3",
    }
    found = inspect(files, ROOTS)
    assert {b.file for b in found.breaches if b.check == "form.version"} == {
        "uv.lock",
        "CHANGELOG.md",
    }
    files["CHANGELOG.md"] = b"\xff"
    assert any(
        b.file == "CHANGELOG.md" and b.check == "form.parse"
        for b in inspect(files, ROOTS).breaches
    )
    del files["CHANGELOG.md"]
    assert inspect(files, ROOTS).unreadable["form.version"] == "CHANGELOG.md"


@pytest.mark.parametrize(
    ("level", "expected", "wrong"),
    [
        ("none", "0.3.2", "0.3.3"),
        ("patch", "0.3.3", "0.3.4"),
        ("minor", "0.4.0", "0.4.1"),
        ("major", "1.0.0", "1.3.2"),
    ],
)
def test_each_bump_class_resets_the_lower_numbers(level, expected, wrong):
    """Only the current or exactly required next version is accepted in development."""
    files = {NOTES: b"# Upgrading\n\n## 1.0.0"}
    assert bump(_candidate("0.3.2"), files, "0.3.2", level) == []
    assert bump(_candidate(expected), files, "0.3.2", level) == []
    (issue,) = bump(_candidate(wrong), files, "0.3.2", level)
    assert (issue.check, issue.file) == ("form.bump", PROJECT)
    assert expected in issue.text


@pytest.mark.parametrize(
    "notes",
    [b"", b"Version 2", b"## Version 20", b"## 1.2.0", b"~~~\n## 2\n~~~"],
)
def test_upgrade_notes_need_a_real_heading_for_the_next_major(notes):
    """A heading inside a code block or naming another release is insufficient."""
    files = {NOTES: notes} if notes else {}
    (issue,) = bump(_candidate("1.4.9"), files, "1.4.9", "major")
    assert (issue.check, issue.file) == ("form.upgrading", NOTES)
    for heading in (b"## 2", b"# v2.0.0", b"## Upgrade to 2.x"):
        assert bump(_candidate("2.0.0"), {NOTES: heading}, "1.4.9", "major") == []


def test_invalid_upgrade_text_and_wrong_major_are_independent():
    """An unreadable guide cannot silently pass or mask a bad version."""
    issues = bump(_candidate("1.0.0"), {NOTES: b"\xff"}, "2.1.0", "major")
    assert {b.check for b in issues} == {"form.parse", "form.bump"}
    assert bump(inspect({}, ROOTS), {}, "2.1.0", "major") == []
