"""Scaffolding is offline, repeatable and safe around existing work."""

import os
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

from mcp_dispatch import _init, _scaffold, cli, tooling


@pytest.fixture
def root(tmp_path, monkeypatch):
    folder = tmp_path / "workspace"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


def contents(folder):
    return {
        f.relative_to(folder): f.read_bytes() for f in folder.rglob("*") if f.is_file()
    }


def test_tooling_requires_an_explicit_initialization_target(root):
    """Direct callers must make the same mutually exclusive choice as CLI users."""
    with pytest.raises(ValueError, match="distribution name"):
        tooling.initialize()
    with pytest.raises(ValueError, match="distribution name"):
        tooling.initialize("stock-room", existing=True)
    assert not list(root.iterdir())


def test_new_distribution_is_complete_except_for_owner_inputs(
    root, monkeypatch, capsys
):
    """No downloads, git operations, host loading or dependency resolution during init."""
    with (
        patch.object(subprocess, "Popen", side_effect=AssertionError),
        patch.object(cli, "load", side_effect=AssertionError),
    ):
        assert cli.main(["init", "Stock-Room"]) == 0
    out, err = capsys.readouterr()
    assert not err and "created Stock-Room/" in out
    assert "required uv.lock" in out and "required LICENSE" in out
    project = root / "Stock-Room"
    files = contents(project)
    assert not any((project / x).exists() for x in ("LICENSE", "uv.lock", ".git"))
    data = tomllib.loads((project / "pyproject.toml").read_text())
    assert data["project"]["name"] == "Stock-Room"
    assert data["dependency-groups"]["dev"] == ["mcp-dispatch[dev]>=1,<2"]
    assert data["project"]["dependencies"] == []
    assert data["tool"]["uv"] == {"exclude-newer": "P2D"}
    assert data["tool"]["mcp-dispatch"]["standard"]["units"]["stock_room"]["tests"] == [
        "tests"
    ]
    assert (project / "src/stock_room/py.typed").is_file()
    assert "contract" in (project / "tests/contract/test_import.py").read_text()
    assert "__all__" in (project / "src/stock_room/__init__.py").read_text()
    assert "check package" in (project / ".github/workflows/check.yml").read_text()
    guide = (project / "AGENTS.md").read_text()
    assert all(f"guide {name}" in guide for name in cli.GUIDES)
    assert "check release --help" in guide and "check package" in guide
    assert "Keep version numbers out of prose" in guide
    assert "pyproject.toml" in guide and "uv.lock" in guide
    assert data["dependency-groups"]["dev"][0] not in guide
    assert data["project"]["version"] not in guide
    assert "at least 48 hours" in guide and "uv sync --locked" in guide
    monkeypatch.chdir(project)
    assert cli.main(["init", "--existing"]) == 0
    out, err = capsys.readouterr()
    assert not err and out.count("unchanged ") == len(files)
    assert contents(project) == files


def test_dispatch_and_trial_projects_keep_the_dependency_cooldown():
    """A local trial wheel still resolves third-party dependencies under the policy."""
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    template = root / "trials/guide/template/pyproject.toml"
    trial = tomllib.loads(template.read_text(encoding="utf-8"))
    assert project["tool"]["uv"] == {"exclude-newer": "P2D"}
    assert trial["tool"]["uv"] == {
        "exclude-newer": "P2D",
        "sources": {"mcp-dispatch": {"path": "__MCP_DISPATCH__"}},
    }


def test_existing_project_can_retain_a_longer_delay():
    """The suggested patch must never relax a stricter local cooldown."""
    template = _scaffold.templates("sample")["pyproject.toml"]
    current = template.replace('"P2D"', '"P7D"')
    assert current != template
    assert _scaffold.patch("pyproject.toml", current, template) == ""


@pytest.mark.contract
def test_the_generated_layout_passes_the_static_standard_with_owner_inputs(root):
    """Give the checker an illustrative resolved dependency and owner-chosen licence."""
    from mcp_dispatch.standard import run

    assert cli.main(["init", "stock-room"]) == 0
    folder = root / "stock-room"
    (folder / "LICENSE").write_text("Owner text.", encoding="utf-8")
    (folder / "uv.lock").write_text(
        '[[package]]\nname="stock-room"\nversion="0.1.0"\n'
        '[[package]]\nname="mcp-dispatch"\nversion="1.0.0"\n',
        encoding="utf-8",
    )
    assert run(folder, measured=False).breaches == ()


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["project", "--existing"],
        [""],
        ["."],
        [".."],
        ["../escape"],
        ["/tmp/test"],
        ["x/y"],
        ["x\\y"],
        ["x y"],
        [".hidden"],
        ["name\npath"],
        ["--unknown"],
    ],
)
def test_bad_names_and_invocations_are_usage_errors(root, args):
    """A malformed request has no filesystem effects."""
    with pytest.raises(SystemExit) as exc:
        cli.main(["init", *args])
    assert exc.value.code == 2
    assert not list(root.iterdir())


@pytest.mark.parametrize(
    ("name", "expected"), [("a..b-c", "a_b_c"), ("2040", "_2040"), ("class", "_class")]
)
def test_import_names_are_valid_python_identifiers(name, expected):
    """Normalize punctuation and keep numeric names and keywords importable."""
    assert _scaffold.package(name) == expected
    compile(f"import {expected}", "<example>", "exec")


def test_conflicting_files_have_a_manual_patch_and_prevent_every_write(root, capsys):
    """Custom instructions, missing metadata and ignore entries are preserved."""
    (root / "AGENTS.md").write_text("Keep local policy.\n", encoding="utf-8")
    (root / "pyproject.toml").write_text('[project]\nname="mine"\n', encoding="utf-8")
    (root / ".gitignore").write_text("local/\n", encoding="utf-8")
    before = contents(root)
    assert cli.main(["init", "--existing"]) == 1
    out, err = capsys.readouterr()
    assert not err and "remaining README.md" in out
    for name in ("pyproject.toml", "AGENTS.md", ".gitignore"):
        assert f"conflict {name}" in out and f"+++ b/{name}" in out
    assert "guide package" in out and "mcp-dispatch[dev]" in out
    assert "-Keep local policy" not in out
    assert contents(root) == before


@pytest.mark.parametrize(
    "path",
    ["src", ".github/workflows", "tests/test_standard.py", "LICENSE", "pyproject.toml"],
)
def test_a_symlink_blocks_the_plan_before_any_write(root, path):
    """Refuse directory, leaf and owner-input links including an external target."""
    outside = root.parent / "private"
    outside.mkdir()
    link = root / path
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(outside, target_is_directory=True)
    assert cli.main(["init", "--existing"]) == 1
    assert not list(outside.iterdir())
    assert not (root / "AGENTS.md").exists()


def test_a_preexisting_project_is_never_replaced_in_new_mode(root):
    """Do not treat a directory, file or link as a fresh destination."""
    (root / "taken").mkdir()
    (root / "empty").symlink_to(root / "missing")
    for name in ("taken", "empty"):
        assert cli.main(["init", name]) == 1
    assert not list((root / "taken").iterdir()) and not (root / "missing").exists()


def test_custom_project_details_survive_completion(root, capsys):
    """Use the declared distribution name and preserve compatible local additions."""
    base = _scaffold.templates("custom-app")
    for path in ("README.md", "AGENTS.md", "pyproject.toml", ".gitignore"):
        (root / path).write_text(base[path] + "\n# local policy\n", encoding="utf-8")
    (root / "LICENSE").write_text("Chosen", encoding="utf-8")
    (root / "uv.lock").write_text("Existing", encoding="utf-8")
    before = contents(root)
    assert cli.main(["init", "--existing"]) == 0
    assert (root / "src/custom_app/__init__.py").exists()
    assert all((root / path).read_bytes() == data for path, data in before.items())
    assert "required " not in capsys.readouterr().out


def test_permissions_are_preflighted_and_not_bypassed(root, monkeypatch):
    """An unwritable output directory aborts the whole operation."""
    real = os.access
    monkeypatch.setattr(
        os,
        "access",
        lambda path, *args, **kw: False if path == "." else real(path, *args, **kw),
    )
    assert cli.main(["init", "--existing"]) == 1
    assert not list(root.iterdir())


def test_changed_inputs_abort_the_second_preflight(root):
    """Preserve files created between planning and application."""
    plan = _init.plan(root, root.name, True)
    (root / "README.md").write_text("concurrent change", encoding="utf-8")
    assert _init.apply(plan) == 1
    assert contents(root) == {Path("README.md"): b"concurrent change"}


def test_interrupted_creation_is_recoverable(root, monkeypatch, capsys):
    """Exclusive publication leaves no partial destination or temporary files."""
    publish = os.link

    def fail(source, destination, **kwargs):
        if destination == "README.md":
            raise PermissionError("cannot publish")
        publish(source, destination, **kwargs)

    with monkeypatch.context() as context:
        context.setattr(os, "link", fail)
        assert cli.main(["init", "--existing"]) == 2
    out, err = capsys.readouterr()
    assert "remaining README.md" in out and "created AGENTS.md" in out
    assert "cannot publish" in err
    assert not (root / "README.md").exists() and not list(root.glob(".mcp-dispatch-*"))
    assert cli.main(["init", "--existing"]) == 0
    assert (root / "README.md").is_file()


@pytest.mark.parametrize(
    ("declaration", "replacement"),
    [
        ('packages = ["src/sample"]', 'packages = ["src/other"]'),
        ('sources = ["src/sample"]', 'sources = ["src/other"]'),
        ('tests = ["tests"]', 'tests = ["tests/unit"]'),
        ('dev = ["mcp-dispatch[dev]>=1,<2"]', 'dev = "mcp-dispatch[dev]>=1,<2"'),
    ],
)
def test_incompatible_existing_layout_prevents_orphaned_files(
    root, capsys, declaration, replacement
):
    """Existing build and unit ownership must include every proposed source and test."""
    metadata = _scaffold.templates("sample")["pyproject.toml"]
    (root / "pyproject.toml").write_text(
        metadata.replace(declaration, replacement), encoding="utf-8"
    )
    before = contents(root)
    assert cli.main(["init", "--existing"]) == 1
    output = capsys.readouterr().out
    assert "conflict pyproject.toml" in output and f"+{declaration}" in output
    assert contents(root) == before


def test_single_unit_implicit_ownership_is_compatible(root):
    """An omitted units table assigns all package sources and tests to the project."""
    metadata = _scaffold.templates("sample")["pyproject.toml"]
    project = root / "pyproject.toml"
    before = metadata.partition("[tool.mcp-dispatch.standard.units.")[0]
    project.write_text(before, encoding="utf-8")
    assert cli.main(["init", "--existing"]) == 0
    assert project.read_text() == before
    assert (root / "src/sample/py.typed").exists()
