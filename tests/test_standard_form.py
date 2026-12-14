"""Static inspection takes an untrusted snapshot and never imports the project."""

import pytest

from mcp_dispatch.standard._form import inspect

ROOTS = frozenset({"src/my_app"})
STATIC = "tests/test_standard.py"
PROJECT = "pyproject.toml"
_TEST = rb'''# A formatting change and a comment
from pathlib import Path

from mcp_dispatch.standard import run


def test_standard() -> None:
    """The package passes the static checks of the standard."""
    report = run(Path(__file__).parent.parent, measured = False)
    assert not report.breaches, '\n'.join(b.text for b in report.breaches)
'''
_METADATA = b"""
[project]
name = "My_app"
version = "1.2.3"
description = "A library"
requires-python = ">=3.12"
readme = "README.md"
license = "MIT"
license-files = ["LICENSE"]

[dependency-groups]
dev = ["mcp-dispatch[dev]>=0.3.2,<1"]

[tool.pytest.ini_options]
markers = ["contract: uses a service"]

[tool.mcp-dispatch.standard]
layers = []
"""
_LOCK = b"""
[[package]]
name = "my-app"
version = "1.2.3"

[[package]]
name = "mcp-dispatch"
version = "0.3.2"
"""


@pytest.fixture
def tree() -> dict[str, bytes]:
    return {
        PROJECT: _METADATA,
        "uv.lock": _LOCK,
        "README.md": b"# My app",
        "AGENTS.md": b"",
        "LICENSE": b"MIT",
        "CHANGELOG.md": b"# Changelog\n\n## [1.2.3] - 2026-12-03\n## 0.1.0",
        STATIC: _TEST,
        "src/my_app/__init__.py": b'__version__ = "1.2.3"\nraise AssertionError()',
        "src/my_app/py.typed": b"",
    }


def test_a_library_can_pass_without_a_host_or_a_runtime_dependency(tree):
    """The project name normalizes in the lock, and the original metadata survives."""
    form = inspect(tree, ROOTS)
    assert not form.breaches and not form.unreadable
    assert form.project["name"] == "My_app"
    assert form.standard == {"layers": []}
    assert form.major == 0


def test_the_layout_names_each_missing_file_and_each_extra_root(tree):
    """A missing manifest cannot conceal the other layout breaches."""
    expected = set(tree) | {"extra/new/__init__.py", "extra/new/py.typed"}
    form = inspect({}, ROOTS | {"extra/new"})
    assert all(b.check == "form.layout" and b.file in b.text for b in form.breaches)
    assert {b.file for b in form.breaches} == expected
    assert form.unreadable["form.pyproject"] == PROJECT
    assert not form.project and form.standard is None


def test_a_package_needs_a_typed_root_in_src(tree):
    """An empty root inventory cannot establish the layout."""
    (issue,) = inspect(tree, frozenset()).breaches
    assert (issue.check, issue.file) == ("form.layout", "src/")


@pytest.mark.parametrize(
    "change",
    [
        _TEST + b"raise TypeError()",
        _TEST.replace(b"False", b"True"),
        _TEST.replace(b"assert not", b"assert"),
        _TEST.replace(b"import run", b"import run as inspect"),
        b"def test_standard(): pass",
        b"def (",
        b"\xff",
    ],
)
def test_the_static_test_cannot_hide_a_different_operation(tree, change):
    """Only the complete approved syntax passes, and the repair is provided."""
    tree[STATIC] = change
    (issue,) = inspect(tree, ROOTS).breaches
    assert (issue.check, issue.file) == ("form.layout", STATIC)
    assert "measured=False" in issue.text and "assert not report.breaches" in issue.text


@pytest.mark.parametrize("path", [PROJECT, "uv.lock"])
@pytest.mark.parametrize("invalid", [b"\xff", b"a=1\na=2"])
def test_malformed_toml_and_its_dependents_have_distinct_results(tree, path, invalid):
    """A parse error names its file while an independent layout error survives."""
    tree[path] = invalid
    del tree["AGENTS.md"]
    form = inspect(tree, ROOTS)
    assert {(b.check, b.file) for b in form.breaches} == {
        ("form.parse", path),
        ("form.layout", "AGENTS.md"),
    }
    assert form.unreadable["form.version"] == path
    if path == PROJECT:
        assert form.unreadable["report.doors"] == path


@pytest.mark.parametrize(
    "key",
    [
        "name",
        "version",
        "description",
        "requires-python",
        "readme",
        "license",
        "license-files",
    ],
)
def test_each_required_project_key_is_identified(tree, key):
    """Diagnostics give the missing TOML key and its location."""
    tree[PROJECT] = _METADATA.replace(key.encode() + b" =", b"other =")
    assert any(
        (b.check, b.file, b.symbol) == ("form.pyproject", PROJECT, key)
        for b in inspect(tree, ROOTS).breaches
    )


def test_the_declared_readme_and_license_files_must_exist(tree):
    """A file with the same basename elsewhere cannot satisfy a declaration."""
    tree[PROJECT] = (
        _METADATA.replace(b'"README.md"', b'{ file = "docs/usage.md" }')
        .replace(b'"MIT"', b'{ file = "legal/COPYING" }')
        .replace(b'["LICENSE"]', b'["LICENSE", "docs/*.txt"]')
    )
    tree["elsewhere/docs/usage.txt"] = b""
    assert {b.symbol for b in inspect(tree, ROOTS).breaches} == {
        "readme",
        "license",
        "license-files",
    }
    tree.update({"docs/usage.md": b"", "legal/COPYING": b"", "docs/info.txt": b""})
    assert not inspect(tree, ROOTS).breaches


def test_missing_marker_and_missing_standard_table_have_separate_corrections(tree):
    """A marker with arguments does not register contract as specified."""
    tree[PROJECT] = _METADATA.replace(b"contract:", b"contract(args):").replace(
        b".standard]", b".other]"
    )
    form = inspect(tree, ROOTS)
    assert form.standard is None
    assert {b.symbol for b in form.breaches} == {
        "markers",
        "tool.mcp-dispatch.standard",
    }


def test_the_standard_must_be_a_table(tree):
    """Wrong shape gives a parse error rather than usable settings."""
    tree[PROJECT] = _METADATA.partition(b"[tool.mcp-dispatch.standard]")[0] + (
        b"[tool.mcp-dispatch]\nstandard = 1"
    )
    form = inspect(tree, ROOTS)
    assert form.standard is None
    assert [b.check for b in form.breaches] == ["form.parse"]


def test_an_unreadable_entry_point_holds_the_inventory(tree):
    """Malformed script and entry-point tables cannot reach the static reader."""
    tree[PROJECT] += b"[project.scripts]\nx = false\n[project.entry-points]\ny = 1"
    form = inspect(tree, ROOTS)
    assert {b.symbol for b in form.breaches} == {"scripts", "entry-points"}
    assert form.unreadable["report.doors"] == PROJECT
    assert "entry-points" not in form.project and "scripts" not in form.project


@pytest.mark.parametrize("spec", ["~=0.3", "==0.3.*", "==0.3.2", ">=0.3,<0.4"])
def test_supported_dependency_spellings_bound_the_same_major(tree, spec):
    """The constraint is a version set and the package name is normalized."""
    tree[PROJECT] = _METADATA.replace(
        b"mcp-dispatch[dev]>=0.3.2,<1", f"MCP_Dispatch[dev] {spec}".encode()
    )
    assert not inspect(tree, ROOTS).breaches


@pytest.mark.parametrize(
    "requirement",
    [
        "mcp-dispatch",
        "mcp-dispatch[dev]>=0.3",
        "mcp-dispatch[dev]>=0.3,<2",
        "mcp-dispatch[dev]>=2,<1",
        "mcp-dispatch[dev]===bad",
        "mcp-dispatch>=0.3,<1",
        "mcp-dispatch[dev]>=0.3,<1; python_version < '2'",
        "invalid dependency !!!",
    ],
)
def test_only_an_effective_single_major_dev_pin_is_accepted(tree, requirement):
    """A locked release alone cannot replace a development requirement."""
    tree[PROJECT] = _METADATA.replace(
        b"mcp-dispatch[dev]>=0.3.2,<1", requirement.encode()
    )
    assert any(b.check == "form.pyproject" for b in inspect(tree, ROOTS).breaches)


def test_the_runtime_and_dev_references_share_one_lock_entry(tree):
    """Reject missing, incompatible and ambiguous locked distributions."""
    tree[PROJECT] = _METADATA.replace(
        b"[dependency-groups]",
        b'dependencies = ["mcp-dispatch>=0.3.2"]\n[dependency-groups]',
    )
    assert not inspect(tree, ROOTS).breaches
    for bad in (
        _LOCK.replace(b"mcp-dispatch", b"other"),
        _LOCK.replace(b"0.3.2", b"0.3.1"),
        _LOCK + b'\n[[package]]\nname="mcp-dispatch"\nversion="0.4.0"',
    ):
        tree["uv.lock"] = bad
        (issue,) = inspect(tree, ROOTS).breaches
        assert (issue.check, issue.file) == ("form.pyproject", "uv.lock")


def test_dispatch_publishes_the_tools_without_depending_on_itself(tree):
    """The dispatch dev extra directly supplies the pinned tools."""
    tree[PROJECT] = _METADATA.replace(b"My_app", b"mcp-dispatch").replace(
        b'[dependency-groups]\ndev = ["mcp-dispatch[dev]>=0.3.2,<1"]',
        b'[project.optional-dependencies]\ndev = ["ruff==0.17.6","pytest>=9,<10","coverage~=7.0"]',
    )
    tree["uv.lock"] = b'[[package]]\nname="mcp-dispatch"\nversion="1.2.3"'
    valid = tree[PROJECT]
    assert not inspect(tree, ROOTS).breaches
    for bad in (
        valid + b'\n[dependency-groups]\ndev = ["MCP_Dispatch[dev]"]',
        valid.replace(b'"coverage~=7.0"', b'"coverage"'),
        valid.replace(b"ruff==0.17.6", b"ruff>=0.17,<1"),
        valid.replace(b"pytest>=9,<10", b"pytest>=9,<11"),
        valid.replace(b"dev =", b"test ="),
    ):
        tree[PROJECT] = bad
        assert any(b.check == "form.pyproject" for b in inspect(tree, ROOTS).breaches)
