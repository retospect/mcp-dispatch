"""Build disposable test installations from a snapshot and its locked tools."""

import hashlib
import os
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from . import _artifact, _catalogue
from ._form import STATIC_TEST
from ._measurement import STATIC_ID, Result
from ._records import Breach
from ._tree import Tree


@dataclass(frozen=True)
class Stage:
    project: Path
    python: Path
    sources: Mapping[str, Path]
    job: Mapping[str, object]
    artifact: _artifact.Artifact | None
    site: Path


def _generated(tree: Tree) -> dict[str, bytes]:
    project = tree.form.project
    if (
        project.get("name") != _catalogue.OWNER
        or _catalogue.SOURCE not in tree.snapshot.files
    ):
        return {}
    data = _catalogue.build(tree.snapshot.files, str(project["version"]))
    return {_catalogue.RESOURCE: data}


def _copy(tree: Tree, project: Path) -> None:
    files = dict(tree.snapshot.files)
    for path, content in _generated(tree).items():
        files.setdefault("src/" + path, content)
    for name, data in files.items():
        dest = project / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as file:
            file.write(data)


def _environment(scratch: Path) -> dict[str, str]:
    paths = os.environ.get("PATH", os.defpath).split(os.pathsep)
    return {
        "PATH": os.pathsep.join(p for p in paths if os.path.isabs(p)),
        "HOME": str(scratch),
        "UV_CACHE_DIR": os.environ.get(
            "UV_CACHE_DIR", str(Path.home() / ".cache" / "uv")
        ),
        "UV_PROJECT_ENVIRONMENT": str(scratch / "venv"),
        "UV_PYTHON": sys.executable,
        "UV_NO_PYTHON_DOWNLOADS": "1",
        "UV_OFFLINE": "1",
        "UV_NO_CONFIG": "1",
        "UV_LINK_MODE": "copy",
    }


def _tools(
    tree: Tree, project: Path, scratch: Path, wheel: Path | None
) -> tuple[Path, Path]:
    env = _environment(scratch)
    command = ["uv", "sync", "--frozen", "--no-install-project", "--no-build"]
    command.append("--all-groups")
    extras = tree.form.project.get("optional-dependencies", {})
    if isinstance(extras, dict) and "dev" in extras:
        command.extend(["--extra", "dev"])
    subprocess.run(command, cwd=project, env=env, check=True, stdout=subprocess.DEVNULL)
    python = scratch / "venv/bin/python"
    if wheel:
        subprocess.run(
            [
                "uv",
                "pip",
                "install",
                "--no-deps",
                "--no-build",
                "--python",
                str(python),
                str(wheel),
            ],
            cwd=project,
            env=env,
            check=True,
            stdout=subprocess.DEVNULL,
        )
    site = subprocess.check_output(
        [
            str(python),
            "-I",
            "-c",
            "import sysconfig;print(sysconfig.get_path('purelib'))",
        ],
        cwd=scratch,
        env=env,
        text=True,
    )
    return python, Path(site.strip())


def reserved(tree: Tree, scratch: Path) -> Result:
    """Execute only the trusted body after checking the exact candidate syntax."""
    start = time.monotonic()
    path = "tests/test_standard.py"
    if any(b.file == path and b.check.startswith("form.") for b in tree.breaches):
        return Result(STATIC_ID, "failed", reason="Missing or altered static test")
    data = scratch / "static"
    _copy(tree, data)
    code = "import sys\n__file__ = sys.argv[1]\n" + STATIC_TEST + "\ntest_standard()"
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code, str(data / path)],
        cwd=scratch,
        env=_environment(scratch),
        capture_output=True,
        text=True,
    )
    if proc.returncode and "AssertionError" not in proc.stderr:
        raise RuntimeError(f"Trusted static interpreter failed: {proc.stderr}")
    return Result(
        STATIC_ID,
        "failed" if proc.returncode else "passed",
        call=time.monotonic() - start,
        reason="Static breaches" if proc.returncode else None,
    )


def _prepare(
    tree: Tree, scratch: Path, wheel: Path | None
) -> tuple[Path | None, _artifact.Artifact | None]:
    if wheel is None:
        return None, None
    target = scratch / wheel.name
    with target.open("xb") as out:
        out.write(wheel.read_bytes())
    return target, _artifact.verify(
        tree.snapshot.files, tree.roots, target, generated=_generated(tree)
    )


def stage(tree: Tree, scratch: Path, wheel: Path | None) -> Stage | tuple[Breach, ...]:
    """Reserve separate import paths for the source and installed modes."""
    candidate, artifact = _prepare(tree, scratch, wheel)
    if artifact and artifact.breaches:
        return artifact.breaches
    project = scratch / "project"
    _copy(tree, project)
    python, site = _tools(tree, project, scratch, candidate)
    paths = [project]
    if artifact:
        if issues := _artifact.installed(artifact, site):
            return issues
        roots = [site / Path(root).name for root in sorted(tree.roots)]
        files = {path: site / name for name, path in artifact.modules.items()}
    else:
        roots = [project / root for root in sorted(tree.roots)]
        files = {p: project / p for p in tree.layout.sources}
        paths.extend(sorted({r.parent for r in roots}))
        (site / "_dispatch_sources.pth").write_text(
            "".join(f"{p}\n" for p in paths[1:]), encoding="utf-8"
        )
    job: dict[str, object] = {
        "owners": dict(tree.layout.tests),
        "sources": list(map(str, roots)),
        "paths": list(map(str, paths)),
    }
    if target := os.environ.get("MCP_DISPATCH_OBSERVATIONS"):
        job["observations"] = target
    return Stage(
        project, python, MappingProxyType(files), MappingProxyType(job), artifact, site
    )


def verify(stage: Stage, origins: Mapping[str, str], tree: Tree) -> tuple[Breach, ...]:
    issues = []
    files = {module: stage.sources[s.file] for module, s in tree.sources.items()}
    for name, path in origins.items():
        if name not in files or files[name] != Path(path):
            msg = f"Import {name} from the selected snapshot, found {path}."
            issues.append(Breach("tests.failed", None, "", name, None, None, msg))
    if stage.artifact:
        issues.extend(_artifact.installed(stage.artifact, stage.site))
    else:
        for path, file in stage.sources.items():
            if (
                file.is_symlink()
                or not file.is_file()
                or file.read_bytes() != tree.snapshot.files[path]
            ):
                issues.append(
                    Breach(
                        "tests.failed",
                        None,
                        path,
                        "",
                        None,
                        None,
                        f"{path} Leave the measured source unchanged.",
                    )
                )
    return tuple(issues)


def fingerprint(files: Mapping[str, bytes]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(os.fsencode(path) + b"\x00")
        digest.update(hashlib.sha256(files[path]).digest())
    return digest.hexdigest()
