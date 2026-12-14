"""The package as it is built: what the source distribution holds."""

from __future__ import annotations

import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
#: what is no part of the project: it is not copied to where the build is tried
NOT_THE_PROJECT = (".git", ".venv", ".*_cache", "__pycache__", "dist", "runs")


@pytest.mark.skipif(shutil.which("uv") is None, reason="the build is run with uv")
@pytest.mark.contract
def test_the_sdist_holds_what_the_tests_load_and_nothing_a_trial_run_left(tmp_path):
    """The sdist holds what the tests load and nothing a trial run left."""
    project = shutil.copytree(
        ROOT, tmp_path / "project", ignore=shutil.ignore_patterns(*NOT_THE_PROJECT)
    )
    # what a trial run leaves behind (trials/README.md)
    left = project / "trials" / "runs" / "20260101T000000" / "stock-haiku-1.jsonl"
    left.parent.mkdir(parents=True)
    left.write_text("{}\n", encoding="utf-8")
    built = subprocess.run(
        ["uv", "build", "--sdist", "--out-dir", str(tmp_path / "dist"), str(project)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    (archive,) = (tmp_path / "dist").glob("*.tar.gz")
    with tarfile.open(archive) as tar:
        held = {name.partition("/")[2] for name in tar.getnames()}
    # the tests load the trial kit's template and its reference plugin
    loaded = {
        "LICENSE",
        "README.md",
        "src/mcp_dispatch/agent_instructions/plugin.md",
        "src/mcp_dispatch/file_guides/find-package-files.md",
        "tests/data/package_files/reference/old.md",
        "tests/data/package_files/reference/seasons.md",
        "tests/data/package_files/templates/calendar.json",
        "tests/conftest.py",
        "tests/helpers.py",
        "trials/guide/reference/skills/keep-stock.md",
        "trials/guide/reference/stock.py",
        "trials/guide/template/pyproject.toml",
        "trials/guide/template/src/labkit/store.py",
    }
    assert sorted(loaded - held) == []
    assert not any(
        name.startswith(("trials/runs/", "trials/results/")) for name in held
    )


def test_the_version_is_said_once_and_the_same_in_both_places():
    import tomllib

    import mcp_dispatch

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert mcp_dispatch.__version__ == project["project"]["version"]
