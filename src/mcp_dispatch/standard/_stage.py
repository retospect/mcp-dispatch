"""Build disposable test installations from a snapshot and its locked tools."""

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from packaging.markers import Marker
from packaging.requirements import InvalidRequirement, Requirement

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


def _entry_points_text(project_table: Mapping[str, object]) -> str:
    sections: dict[str, dict[str, str]] = {}
    for key, group in (("scripts", "console_scripts"), ("gui-scripts", "gui_scripts")):
        table = project_table.get(key)
        if isinstance(table, Mapping) and table:
            sections[group] = {
                str(k): str(v) for k, v in table.items() if isinstance(v, str)
            }
    groups = project_table.get("entry-points")
    if isinstance(groups, Mapping):
        for group, entries in groups.items():
            if isinstance(entries, Mapping) and entries:
                sections[str(group)] = {
                    str(k): str(v) for k, v in entries.items() if isinstance(v, str)
                }
    blocks = []
    for group in sorted(sections):
        lines = [f"[{group}]"]
        lines.extend(f"{k} = {v}" for k, v in sorted(sections[group].items()))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _with_extra(requirement: str, extra: str) -> str:
    try:
        parsed = Requirement(requirement)
    except InvalidRequirement:
        sep = " ; " if "@" in requirement else "; "
        return f"{requirement.strip()}{sep}extra == {extra!r}"
    extra_marker = f"extra == {extra!r}"
    parsed.marker = (
        Marker(extra_marker)
        if parsed.marker is None
        else Marker(f"({parsed.marker}) and {extra_marker}")
    )
    return str(parsed)


def _extra_lines(project_table: Mapping[str, object]) -> list[str]:
    extras = project_table.get("optional-dependencies")
    if not isinstance(extras, Mapping):
        return []
    lines: list[str] = []
    for extra, reqs in sorted(extras.items()):
        if not isinstance(extra, str) or not isinstance(reqs, list):
            continue
        lines.append(f"Provides-Extra: {extra}")
        lines.extend(
            f"Requires-Dist: {_with_extra(req, extra)}"
            for req in reqs
            if isinstance(req, str)
        )
    return lines


def _write_dist_info(
    project_table: Mapping[str, object], project: Path, site: Path
) -> None:
    """Install editable-style .dist-info so importlib.metadata works in source mode."""
    name = project_table.get("name")
    version = project_table.get("version")
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(version, str)
        or not version
    ):
        return
    normalized = re.sub(r"[-_.]+", "_", name).lower()
    dist_info = site / f"{normalized}-{version}.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    meta = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    if isinstance(desc := project_table.get("description"), str) and desc:
        meta.append(f"Summary: {desc}")
    if isinstance(req_py := project_table.get("requires-python"), str) and req_py:
        meta.append(f"Requires-Python: {req_py}")
    if isinstance(deps := project_table.get("dependencies"), list):
        meta.extend(f"Requires-Dist: {dep}" for dep in deps if isinstance(dep, str))
    meta.extend(_extra_lines(project_table))
    (dist_info / "METADATA").write_text("\n".join(meta) + "\n", encoding="utf-8")
    (dist_info / "direct_url.json").write_text(
        json.dumps({"url": project.as_uri(), "dir_info": {"editable": True}}),
        encoding="utf-8",
    )
    if ep_text := _entry_points_text(project_table):
        (dist_info / "entry_points.txt").write_text(ep_text, encoding="utf-8")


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
        _write_dist_info(tree.form.project, project, site)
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
