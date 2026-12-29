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
    """The declared version in pyproject.toml matches mcp_dispatch.__version__."""
    import tomllib

    import mcp_dispatch

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert mcp_dispatch.__version__ == project["project"]["version"]


@pytest.mark.skipif(shutil.which("uv") is None, reason="the build is run with uv")
@pytest.mark.contract
def test_built_wheel_installs_non_editably_with_verified_rules_and_package_files(
    tmp_path: Path,
):
    """Build a real wheel, install it into a clean venv, and verify guides and package-file."""
    import base64
    import hashlib
    import os
    import sys
    import sysconfig
    import zipfile

    dist = tmp_path / "dist"
    built = subprocess.run(
        [
            "uv",
            "build",
            "--wheel",
            "--offline",
            "--out-dir",
            str(dist),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert built.returncode == 0, built.stderr
    (wheel,) = dist.glob("mcp_dispatch-*.whl")

    with zipfile.ZipFile(wheel) as archive:
        names = set(archive.namelist())
        assert "mcp_dispatch/rules.json" in names
        (record_name,) = [n for n in names if n.endswith(".dist-info/RECORD")]
        rules_bytes = archive.read("mcp_dispatch/rules.json")
        digest = (
            base64.urlsafe_b64encode(hashlib.sha256(rules_bytes).digest())
            .decode()
            .rstrip("=")
        )
        record_text = archive.read(record_name).decode("utf-8")
        assert (
            f"mcp_dispatch/rules.json,sha256={digest},{len(rules_bytes)}" in record_text
        )

    venv = tmp_path / "venv"
    subprocess.run(
        ["uv", "venv", "--offline", "--python", sys.executable, str(venv)],
        check=True,
        capture_output=True,
        text=True,
    )
    python = venv / "bin" / "python"
    cli_bin = venv / "bin" / "mcp-dispatch"
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--offline",
            "--no-deps",
            "--python",
            str(python),
            str(wheel),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    # Expose runtime deps (pydantic) from the test runner's site-packages after venv's
    # own site-packages so the installed wheel's CLI and package stay strictly isolated
    # from the checkout without requiring PyPI simple-index metadata offline.
    venv_site = Path(
        subprocess.run(
            [
                str(python),
                "-c",
                "import sysconfig; print(sysconfig.get_path('purelib'))",
            ],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    )
    dep_paths = dict.fromkeys(
        p for p in (sysconfig.get_path("purelib"), sysconfig.get_path("platlib")) if p
    )
    (venv_site / "_deps.pth").write_text("\n".join(dep_paths) + "\n", encoding="utf-8")

    env = {
        k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "VIRTUAL_ENV")
    }
    guide_pkg = subprocess.run(
        [str(cli_bin), "guide", "package"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert guide_pkg.returncode == 0, guide_pkg.stderr
    assert "size.file" in guide_pkg.stdout

    guide_rule = subprocess.run(
        [str(cli_bin), "guide", "rule", "size.file"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert guide_rule.returncode == 0, guide_rule.stderr
    assert (
        "mcp-dispatch/size.file" in guide_rule.stdout
        and "limit = 400" in guide_rule.stdout
    )

    check_pf = subprocess.run(
        [
            str(python),
            "-c",
            (
                "import tempfile\n"
                "from pathlib import Path\n"
                "import mcp_dispatch\n"
                f"assert Path(mcp_dispatch.__file__).resolve().is_relative_to(Path({str(venv)!r}).resolve())\n"
                "from mcp_dispatch import Dispatch, GET, PackageFiles, Plugin, package_file_plugin\n"
                "with tempfile.TemporaryDirectory() as d:\n"
                "    p = Path(d) / 'files'\n"
                "    p.mkdir()\n"
                "    (p / 'hello.txt').write_text('hi wheel', encoding='utf-8')\n"
                "    class Demo(Plugin):\n"
                "        '''Demo.'''\n"
                "        package_files = PackageFiles(p)\n"
                "    disp = Dispatch(skill_search='words')\n"
                "    disp.add('demo', Demo)\n"
                "    disp.add('package-file', package_file_plugin(GET))\n"
                "    assert disp.registry.files.read_text('demo/hello.txt') == 'hi wheel'\n"
                "    assert 'find-package-files' in disp.registry.skills\n"
            ),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert check_pf.returncode == 0, check_pf.stderr
