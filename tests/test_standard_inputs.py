"""Git and disk views of a project are inputs to the same static checks."""

import os
import subprocess
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from mcp_dispatch.standard._inputs import release, snapshot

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
    assert release(tmp_path) is None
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
    assert release(repo) is None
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
    assert release(repo) == ("2.10.0", best)
    assert snapshot(repo, "v2.10.0").revision == best


def test_a_tag_on_the_initial_commit_is_not_its_own_predecessor(repo: Path) -> None:
    """There is no release baseline at the very first candidate."""
    revision = commit_revision(repo)
    git(repo, "tag", "v1.0.0")
    assert release(repo) is None
    (repo / "new.py").write_bytes(b"added")
    assert release(repo) == ("1.0.0", revision)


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
