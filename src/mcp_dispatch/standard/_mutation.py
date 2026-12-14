"""Run one context-selected unit suite per mutation in a fresh source copy."""

import codecs
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any

from . import _measurement, _sites, _stage, _watch
from ._analysis import Analysis
from ._measurement import Run
from ._records import Breach
from ._sites import Site
from ._static import Comparison
from ._tree import Tree


@dataclass(frozen=True)
class Evidence:
    sites: int | None = None
    seconds: float | None = None
    findings: tuple[Breach, ...] = ()
    incomplete: tuple[str, ...] = ()


def _select(data: Comparison, coverage: Analysis, run: Run) -> list[tuple[str, Site]]:
    assert data.delta is not None
    cases = {case.id for case in run.cases}
    units = frozenset(case.id for case in run.cases if case.suite == "unit")
    selected = []
    for module, source in sorted(data.head.sources.items(), key=lambda p: p[1].file):
        path = source.file
        if not (changed := data.delta.lines.get(path)):
            continue
        contexts = coverage.contexts.get(path)
        if contexts is None:
            raise ValueError(f"{path} Restore the missing coverage contexts.")
        if any(set(contexts.get(n, ())) - cases for n in changed):
            raise ValueError(f"{path} Reconcile the unknown coverage context.")
        for site in _sites.sites(source, changed, contexts, units):
            selected.append((module, site))
    return selected


def _launch(python: Path, folder: Path, job: dict[str, object]) -> int | None:
    config = folder / "job.json"
    config.write_text(json.dumps(job), encoding="utf-8")
    with subprocess.Popen(
        [
            python,
            "-I",
            "-B",
            _watch._SCRIPT,
            config,
        ],
        cwd=folder / "project",
        env=_watch._environment(python, folder),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        try:
            return process.wait(timeout=_measurement._UNIT)
        except subprocess.TimeoutExpired:
            return None
        finally:
            if process.returncode is None:
                _watch._stop(process)


def _result(
    row: dict[str, Any], status: int, target: str, tests: tuple[str, ...]
) -> bool:
    """Only a successful rerun of the exact selected IDs can prove survival."""
    if (
        type(row["exit"]) is not int
        or row["exit"] != status
        or row["origin"] not in (target, None)
    ):
        raise ValueError("Check pytest exit and module origin.")
    if row["error"] is True and status in (1, 2):
        return False
    if row["error"] is not False or sorted(row["collected"]) != list(tests):
        raise ValueError("Restore the selected unit tests.")
    outcomes = row["outcomes"]
    if not isinstance(outcomes, dict) or set(outcomes) - set(tests):
        raise ValueError("Check the selected test outcomes.")
    if status == 1 and any(v in ("failed", "error") for v in outcomes.values()):
        return False
    if (
        status == 0
        and row["origin"] == target
        and outcomes == dict.fromkeys(tests, "passed")
    ):
        return True
    raise ValueError("Restore complete passing or failing outcomes.")


def _rerun(tree: Tree, python: Path, module: str, site: Site, folder: Path) -> bool:
    project = folder / "project"
    _stage._copy(tree, project)
    target = project / site.source.file
    altered = site.altered()
    if tree.snapshot.files[site.source.file].startswith(codecs.BOM_UTF8):
        altered = codecs.BOM_UTF8 + altered
    target.write_bytes(altered)
    roots = [project / root for root in sorted(tree.roots)]
    loaded, events = folder / "loaded", folder / "events.json"
    job: dict[str, object] = {
        "module": module,
        "target": str(target),
        "sources": list(map(str, roots)),
        "paths": [str(project), *sorted({str(root.parent) for root in roots})],
        "selected": site.tests,
        "loaded": str(loaded),
        "events": str(events),
    }
    status = _launch(python, folder, job)
    if (
        loaded.is_symlink()
        or not loaded.is_file()
        or loaded.read_text(encoding="utf-8") != str(target)
        or target.is_symlink()
        or target.read_bytes() != altered
    ):
        raise ValueError("Confirm execution of the unchanged mutant.")
    if status is None:
        return False
    if events.is_symlink() or not events.is_file():
        raise ValueError("Restore the missing pytest observations.")
    row = json.loads(events.read_text(encoding="utf-8"))
    return _result(row, status, str(target), site.tests)


def measure(
    data: Comparison, coverage: Analysis, run: Run, python: Path, scratch: Path
) -> Evidence:
    """Exclude advisory costs from ordinary test clocks and retain every gap."""
    if data.delta is None:
        return Evidence()
    started = monotonic()
    try:
        selected = _select(data, coverage, run)
    except ValueError as exc:
        return Evidence(incomplete=(f"Mutation selection unavailable. {exc}",))
    passed = {r.id for r in run.results if r.outcome == "passed"}
    gaps = []
    findings = []
    for module, site in selected:
        try:
            if not passed.issuperset(site.tests):
                raise ValueError("Establish a passing baseline for the selected tests.")
            with TemporaryDirectory(dir=scratch.resolve()) as temp:
                survived = _rerun(data.head, python, module, site, Path(temp))
            if survived:
                findings.append(site.finding())
        except (ValueError, KeyError, TypeError, RecursionError, OSError) as exc:
            detail = (
                str(exc) if type(exc) is ValueError else "Restore mutation evidence."
            )
            gaps.append(
                f"{site.source.file}:{site.node.lineno}:{site.node.col_offset + 1} "
                f"Mutation incomplete. {detail}"
            )
    elapsed = round(monotonic() - started, 1)
    return Evidence(len(selected), elapsed, tuple(findings), tuple(gaps))
