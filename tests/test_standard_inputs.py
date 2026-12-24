"""Git and disk views of a project are inputs to the same static checks."""

import os
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from mcp_dispatch.standard import run
from mcp_dispatch.standard._inputs import release, snapshot
from tests.test_standard_static import MANIFEST
from tests.test_standard_static import snapshot as example

pytestmark = pytest.mark.contract


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        [
            "git",
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "tag.gpgsign=false",
            "-c",
            "core.hooksPath=/dev/null",
            *args,
        ],
        cwd=root,
        check=True,
        env={
            "PATH": os.environ["PATH"],
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        },
        capture_output=True,
        encoding="utf-8",
    )
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-b", "main")
    return tmp_path


def commit(root: Path) -> None:
    git(root, "add", "-A")
    git(root, "commit", "--allow-empty", "-m", "fixture")


def commit_revision(root: Path) -> str:
    commit(root)
    return git(root, "rev-parse", "HEAD")


def test_the_working_tree_combines_the_index_and_nonignored_new_files(
    repo: Path,
) -> None:
    """Read current bytes, keeping index membership distinct from existence."""
    (repo / ".gitignore").write_bytes(b"*.tmp\n")
    (repo / "ignored.tmp").write_bytes(b"not tracked")
    (repo / "kept.tmp").write_bytes(b"tracked")
    git(repo, "add", "-f", "kept.tmp")
    (repo / "old").touch()
    (repo / "vanished").touch()
    commit(repo)
    (repo / "vanished").unlink()
    (repo / "old").write_bytes(b"current")
    (repo / "staged").write_bytes(b"index")
    git(repo, "add", "staged")
    (repo / "staged").write_bytes(b"unstaged")
    (repo / "line\nbreak").write_bytes(b"\0bytes\xff")
    (repo / "-new").touch()
    view = snapshot(repo)
    assert view.revision is None
    assert view.tracked == {".gitignore", "kept.tmp", "old", "vanished", "staged"}
    assert view.files == {
        ".gitignore": b"*.tmp\n",
        "kept.tmp": b"tracked",
        "old": b"current",
        "staged": b"unstaged",
        "line\nbreak": b"\0bytes\xff",
        "-new": b"",
    }
    assert not view.breaches
    assert snapshot(repo) == view


def test_a_revision_uses_raw_blobs_even_when_archiving_would_change_them(
    repo: Path,
) -> None:
    """An old tree preserves binary, empty, unusual names and export-ignored files."""
    original = {
        ".gitattributes": b"excluded export-ignore\n",
        "excluded": b"keep",
        "tab\tline\n": b"1234\n\0\xff",
        "empty": b"",
        "run.py": b"raise AssertionError('candidate code ran')",
    }
    for name, blob in original.items():
        (repo / name).write_bytes(blob)
    sha = commit_revision(repo)
    (repo / "excluded").unlink()
    (repo / "new").write_bytes(b"new")
    commit(repo)
    old = snapshot(repo, "HEAD~1")
    assert old.files == original
    assert old.tracked == frozenset(original)
    assert old.revision == sha
    assert old == snapshot(repo, sha)
    assert old.breaches == ()


def test_git_views_are_relative_to_the_requested_project(repo: Path) -> None:
    """A project inside a repository excludes siblings, even before creation."""
    (repo / "sibling.py").touch()
    older = commit_revision(repo)
    project = repo / "sub"
    project.mkdir()
    (project / "x.py").write_bytes(b"first")
    commit(repo)
    (project / "new.py").write_bytes(b"second")
    assert snapshot(project, older).files == {}
    assert snapshot(project, "HEAD").files == {"x.py": b"first"}
    current = snapshot(project)
    assert current.files == {"x.py": b"first", "new.py": b"second"}
    assert current.tracked == {"x.py"}


def test_static_input_needs_no_repository_and_is_immutable(tmp_path: Path) -> None:
    """A plain project lacks index evidence and cannot supply a revision."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "data").write_bytes(b"original")
    view = snapshot(tmp_path)
    (tmp_path / "sub" / "data").write_bytes(b"edited")
    assert view.files == {"sub/data": b"original"}
    assert view.tracked is view.revision is None
    assert release(tmp_path).previous is None
    with pytest.raises(TypeError):
        view.files["sub/data"] = b"changed"
    with pytest.raises(FrozenInstanceError):
        setattr(view, "revision", "other")
    with pytest.raises(ValueError):
        snapshot(tmp_path, "HEAD")
    with pytest.raises(ValueError):
        snapshot(tmp_path / "sub" / "data")


def test_unborn_repository_and_bad_revisions_are_distinct(repo: Path) -> None:
    """An empty tree is a valid current input but it has no HEAD or release."""
    assert snapshot(repo).tracked == frozenset()
    assert release(repo).previous is None
    commit(repo)
    for rev in ("nonexistent", "--help", "--verify", "HEAD^{tree}", ""):
        with pytest.raises(ValueError):
            snapshot(repo, rev)


def test_symlinks_never_load_their_targets(repo: Path) -> None:
    """Reject file links and directory replacements, including old symlink blobs."""
    outside = repo.parent / f"{repo.name}-external"
    outside.mkdir()
    (outside / "data").write_bytes(b"outside")
    (repo / "sub").mkdir()
    (repo / "sub" / "data").write_bytes(b"inside")
    (repo / "file").symlink_to(outside / "data")
    commit(repo)
    (repo / "sub" / "data").unlink()
    (repo / "sub").rmdir()
    (repo / "sub").symlink_to(outside, target_is_directory=True)
    current = snapshot(repo)
    assert "sub/data" not in current.files
    for view in (current, snapshot(repo, "HEAD")):
        assert "file" not in view.files
        assert b"outside" not in view.files.values()
        assert {b.check for b in view.breaches} == {"form.layout"}
        assert "file" in {b.file for b in view.breaches}


def test_non_git_inputs_reject_links_and_pipes_without_opening_them(
    tmp_path: Path,
) -> None:
    """A special file must never block a read or redirect it outside the root."""
    (tmp_path / "link").symlink_to(tmp_path.parent, target_is_directory=True)
    os.mkfifo(tmp_path / "pipe")
    result = snapshot(tmp_path)
    assert not result.files
    assert {b.file for b in result.breaches} == {"pipe", "link"}


def test_git_uses_no_candidate_monitor_or_environment_override(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The candidate cannot launch its fsmonitor hook or select another index."""
    (repo / "data").write_bytes(b"tracked")
    commit(repo)
    git(repo, "config", "core.fsmonitor", "touch monitor-ran")
    monkeypatch.setenv("GIT_INDEX_FILE", str(repo / "unrelated"))
    assert snapshot(repo).tracked == {"data"}
    assert not (repo / "monitor-ran").exists()


def test_release_is_the_highest_prior_ancestral_version(repo: Path) -> None:
    """Ignore other branches, nonrelease tags and a tag on the candidate."""
    commit(repo)
    git(repo, "tag", "v2.9.9")
    git(repo, "switch", "-c", "elsewhere")
    (repo / "side").touch()
    commit(repo)
    git(repo, "tag", "v10.0.0")
    git(repo, "switch", "main")
    best = commit_revision(repo)
    git(repo, "tag", "-a", "v2.10.0", "-m", "prior")
    commit(repo)
    git(repo, "tag", "v2.9.10")
    git(repo, "tag", "v3.0.0.dev1")
    git(repo, "tag", "v9.0")
    git(repo, "tag", "v8.0.0-alpha")
    commit(repo)
    git(repo, "tag", "v3.0.0")
    assert release(repo).previous == ("2.10.0", best)
    assert snapshot(repo, "v2.10.0").revision == best


def test_a_tag_on_the_initial_commit_is_not_its_own_predecessor(repo: Path) -> None:
    """There is no release baseline at the very first candidate."""
    revision = commit_revision(repo)
    git(repo, "tag", "v1.0.0")
    assert release(repo).previous is None
    (repo / "new.py").write_bytes(b"added")
    assert release(repo).previous == ("1.0.0", revision)


def project(folder: Path, name: str, version: str) -> Path:
    folder.mkdir(exist_ok=True)
    meta = folder / "pyproject.toml"
    meta.write_text(f'[project]\nname = "{name}"\nversion = "{version}"\n')
    return meta


def test_nested_release_retains_root_tags_as_separate_evidence(repo: Path) -> None:
    """A first nested release can coexist with complete root release history."""
    project(repo, "Root_Pkg", "8.0.0")
    first = commit_revision(repo)
    git(repo, "tag", "v8.0.0")
    child = repo / "a folder"
    project(child, "child", "1.0.0")
    published = commit_revision(repo)
    git(repo, "tag", "-a", "v1.0.0", "-m", "child")
    history = release(child)
    assert history.previous is None and history.uncertain is None
    assert history.excluded == (("v8.0.0", first, "root-pkg"),)
    assert release(repo).previous == ("8.0.0", first)
    project(repo, "Root_Pkg", "9.0.0")
    last = commit_revision(repo)
    git(repo, "tag", "v9.0.0")
    project(child, "child", "1.1.0")
    commit(repo)
    from mcp_dispatch.standard import _static

    data = _static.compare(child, None)
    evidence = _static.release_inputs(data)
    assert evidence["tag"] == "v1.0.0"
    assert evidence["revision"] == published
    assert evidence["excluded_distribution_tags"] == (
        ("v9.0.0", last, "root-pkg"),
        ("v8.0.0", first, "root-pkg"),
    )
    assert release(repo).previous == ("9.0.0", last)


def test_a_higher_nested_version_is_not_a_root_predecessor(repo: Path) -> None:
    """The root also needs its own release, even with multiple distributions."""
    project(repo, "root", "1.0.0")
    first = commit_revision(repo)
    git(repo, "tag", "v1.0.0")
    child = repo / "sub"
    project(child, "Child.Pkg", "9.0.0")
    published = commit_revision(repo)
    git(repo, "tag", "v9.0.0")
    project(repo, "root", "1.1.0")
    commit(repo)
    history = release(repo)
    assert history.excluded == (("v9.0.0", published, "child-pkg"),)
    assert history.previous == ("1.0.0", first)
    assert release(child).previous == ("9.0.0", published)


@pytest.mark.parametrize(
    "case",
    [
        "root moved",
        "different path",
        "different project",
        "ambiguous",
        "same version",
        "uncommitted rename",
        "missing",
        "symlink",
        "bad toml",
        "bad name",
        "version mismatch",
        "short version",
        "dynamic",
        "missing version",
        "wrong type",
    ],
)
def test_an_uncertain_owner_never_discards_the_prior_tag(repo: Path, case: str) -> None:
    """Do not infer a first release from missing, ambiguous or moved metadata."""
    child = repo / "sub"
    meta = project(repo, "root", "8.0.0")
    if case == "root moved":
        project(repo, "Child_Pkg", "8.0.0")
    if case == "different path":
        project(repo / "earlier", "Child.Pkg", "0.5.0")
    if case == "different project":
        project(child, "other", "0.5.0")
    if case == "ambiguous":
        project(repo / "other", "other", "8.0.0")
    if case == "same version":
        project(child, "child-pkg", "8.0.0")
    if case == "missing":
        meta.unlink()
    if case == "symlink":
        project(repo / "link", "third", "2.0.0").unlink()
        (repo / "link/pyproject.toml").symlink_to("../pyproject.toml")
    if case == "bad toml":
        meta.write_bytes(b"\xff")
    if case == "bad name":
        project(repo, "bad name", "8.0.0")
    if case == "version mismatch":
        project(repo, "root", "9.0.0")
    if case == "short version":
        project(repo, "root", "8.0")
    if case == "dynamic":
        meta.write_text(meta.read_text() + 'dynamic=["version"]\n')
    if case == "missing version":
        meta.write_text('[project]\nname="root"\n')
    if case == "wrong type":
        meta.write_text('[project]\nname=42\nversion="8.0.0"\n')
    old = commit_revision(repo)
    git(repo, "tag", "v8.0.0")
    project(repo, "root", "9.0.0")
    project(child, "child-pkg", "1.0.0")
    commit(repo)
    if case == "uncommitted rename":
        project(child, "renamed", "1.0.0")
    history = release(child)
    assert history.previous == ("8.0.0", old)
    assert history.uncertain == ("v8.0.0", old) and not history.excluded


def test_unstaged_file_directory_swaps_are_additions_and_deletions(repo: Path) -> None:
    """An obsolete tracked prefix must not be mistaken for an unreadable input."""
    (repo / "file").touch()
    (repo / "folder").mkdir()
    (repo / "folder" / "old").touch()
    commit(repo)
    (repo / "file").unlink()
    (repo / "file").mkdir()
    (repo / "file" / "new").touch()
    (repo / "folder" / "old").unlink()
    (repo / "folder").rmdir()
    (repo / "folder").touch()
    view = snapshot(repo)
    assert view.tracked == {"file", "folder/old"}
    assert view.files == {"file/new": b"", "folder": b""}
    assert view.breaches == ()


def test_a_gitlink_cannot_masquerade_as_a_regular_package_input(repo: Path) -> None:
    """Only plain files can be compared with the wheel, never submodule commits."""
    revision = commit_revision(repo)
    git(repo, "update-index", "--add", "--cacheinfo", f"160000,{revision},vendor")
    view = snapshot(repo)
    assert view.tracked == {"vendor"}
    assert view.files == {}
    assert [(b.check, b.file) for b in view.breaches] == [("form.layout", "vendor")]


_ROOT, _API = "src/demo/__init__.py", "src/demo/api.py"
_BARE, _LITERAL = b"current = 1\n", b'__all__ = ["current"]\ncurrent = 1\n'
_BODY = b"""__all__ = ["fetch"]
def fetch(key):
    return key.strip()
def _relay(key):
    return fetch(key)
class Plugin:
    pass
raise AssertionError("Static checks must never run the application")
"""
_OLD = MANIFEST.split(b"[tool.mcp-dispatch.standard]")[0] + (
    b'[project.entry-points."demo.plugins"]\nentry="demo.api:Plugin"\n'
)
_ADOPT = b'[tool.mcp-dispatch.standard]\nlayers=[["api"]]\nlegacy.files=["src/demo/api.py"]\n'
_DEFECTS = {
    ("doors.documented", _API, "Plugin"),
    ("doors.documented", _API, "fetch"),
    ("doors.typed", _API, "fetch"),
    ("size.forwarder", _API, "_relay"),
}
_UNUSED = _DEFECTS | {("legacy.stale", _API, "")}


def _adopt(repo: Path, root: bytes = _BARE, exports: bytes = b'["fetch"]') -> None:
    """Tag a pre-standard release on old, then adopt the standard on main."""
    api = _BODY.replace(b'["fetch"]', exports)
    old = dict(example().files) | {"pyproject.toml": _OLD, _ROOT: root, _API: api}
    new = {"pyproject.toml": _OLD + _ADOPT, _ROOT: _LITERAL, _API: _BODY}
    commit(repo)
    for label, files in (("old", old), ("adopted", new)):
        for name, data in files.items():
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_bytes(data)
        commit(repo)
        git(repo, "branch", label)
    git(repo, "tag", "v1.0.0", "old")


@pytest.mark.parametrize(
    ("root", "exports", "visible"),
    [
        (_BARE, b'["fetch"]', set()),
        (_BARE, b"[]", {d for d in _DEFECTS if d[2] == "fetch"}),
        (b"__all__ = names()\n", b'["fetch"]', _UNUSED),
        (_BARE, b'["fetch", "gone"]', _UNUSED),
    ],
    ids=["proven", "new-export", "dynamic-root", "unresolved-name"],
)
def test_first_adoption_exempts_only_defects_proven_by_the_original_bytes(
    repo: Path, root: bytes, exports: bytes, visible: set[tuple[str, str, str]]
) -> None:
    """A missing root list hides no proven evidence and creates no verdict."""
    _adopt(repo, root, exports)
    report = run(repo, "old", measured=False)
    assert {(b.check, b.file, b.symbol) for b in report.breaches} == visible
    assert report.base == git(repo, "rev-parse", "old")
    assert report.door_list and report.doors is None and report.bump is None
    reasons = {row["check"]: row["reason"] for row in report.skipped}
    assert reasons["report.doors"] == reasons["form.bump"] == f"unreadable {_ROOT}"


def test_a_literal_base_root_still_compares_doors_and_release(repo: Path) -> None:
    """A complete original inventory already matches and compares."""
    _adopt(repo, _LITERAL)
    report = run(repo, "old", measured=False)
    assert report.breaches == ()
    assert report.doors == {"added": (), "removed": (), "changed": ()}
    assert report.bump == "none"


def test_evidence_comes_only_from_the_revision_that_was_chosen(repo: Path) -> None:
    """An earlier or unknown base is never swapped for the tagged old branch."""
    _adopt(repo)
    report = run(repo, "old~1", measured=False)
    expected = _UNUSED | {("legacy.grew", _API, "")}
    assert {(b.check, b.file, b.symbol) for b in report.breaches} == expected
    assert report.base == git(repo, "rev-parse", "old~1")
    assert report.doors is None and report.bump is None
    with pytest.raises(ValueError, match="known Git commit"):
        run(repo, "absent", measured=False)
