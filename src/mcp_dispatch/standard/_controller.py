"""Reconcile trusted and candidate observations before disposing of the workspace."""

import hashlib
from collections.abc import Mapping
from dataclasses import replace
from importlib.metadata import distributions
from pathlib import Path
from types import MappingProxyType

from . import _analysis, _measurement, _mutation, _stage, _watch
from ._measurement import STATIC_ID, Case, Measurement, Result, Run
from ._records import Breach
from ._static import Comparison, Observations, release_inputs


def _incomplete(issues: tuple[Breach, ...], reason: str) -> Observations:
    measured = Measurement(issues, (), (), (reason,))
    return Observations(
        measured,
        MappingProxyType(
            {
                "mutation_sites": None,
                "mutation_seconds": None,
                "incomplete": measured.incomplete,
            }
        ),
    )


def _with_static(run: Run, static: Result) -> Run:
    reserved = Case(STATIC_ID, None, "static")
    return replace(run, cases=(*run.cases, reserved), results=(*run.results, static))


def _providers(site: Path) -> Mapping[str, str]:
    return MappingProxyType(
        {d.name: d.version for d in distributions(path=[str(site)])}
    )


def _evidence(
    data: Comparison,
    stage: _stage.Stage,
    result: _watch.Observed,
    measured: Measurement,
    mutation: _mutation.Evidence,
) -> Mapping[str, object]:
    tree = data.head
    resources = (
        stage.artifact.resources
        if stage.artifact
        else {
            path: path
            for path in tree.snapshot.files
            if path.startswith(tuple(root + "/" for root in tree.roots))
            and path not in tree.layout.sources
        }
    )
    elapsed = sum(s.seconds for s in result.run.suites if s.suite == "integration")
    return MappingProxyType(
        {
            "release": release_inputs(data),
            "lock_digest": hashlib.sha256(
                tree.snapshot.files.get("uv.lock", b"")
            ).hexdigest(),
            "providers": _providers(stage.site),
            "collected": tuple(sorted([STATIC_ID, *(c.id for c in result.run.cases)])),
            "origins": MappingProxyType(dict(result.origins)),
            "resources": MappingProxyType(dict(resources)),
            "inventory_digest": _stage.fingerprint(tree.snapshot.files),
            "wheel_digest": stage.artifact.digest if stage.artifact else None,
            "integration_seconds": round(elapsed, 1),
            "total_seconds": round(result.seconds, 1),
            "mutation_sites": mutation.sites,
            "mutation_seconds": mutation.seconds,
            "incomplete": measured.incomplete,
        }
    )


def _reconcile(
    data: Comparison,
    run: Run,
    coverage: _analysis.Analysis,
    issues: tuple[Breach, ...],
    incomplete: tuple[str, ...],
) -> Measurement:
    head = data.head
    sources = {p: (unit, head.counts[p]) for p, unit in head.layout.sources.items()}
    measured = _measurement.measure(
        run, sources, coverage.coverage, data.delta.lines if data.delta else None
    )
    faults = tuple(
        Breach("tests.failed", None, "", "coverage", None, None, reason)
        for reason in coverage.incomplete
    )
    gaps = (
        measured.incomplete
        + incomplete
        + coverage.incomplete
        + tuple(b.text for b in issues)
    )
    return replace(
        measured, breaches=measured.breaches + issues + faults, incomplete=gaps
    )


def collect(data: Comparison, scratch: Path, wheel: Path | None) -> Observations:
    """Static code and candidate pytest execute in separate interpreters."""
    tree = data.head
    if any(
        b.check in {"form.parse", "form.layout", "form.pyproject"}
        for b in tree.breaches
    ):
        return _incomplete(
            (), "Repair the project layout and syntax before measurement."
        )
    static = _stage.reserved(tree, scratch)
    stage = _stage.stage(tree, scratch, wheel)
    if isinstance(stage, tuple):
        return _incomplete(stage, "Repair the wheel inventory before collecting tests.")
    result = _watch.watch(stage.python, stage.project, stage.job, scratch)
    observed = _with_static(result.run, static)
    errors = _stage.verify(stage, result.origins, tree)
    coverage = _analysis.analyze(result.data, stage.sources, scratch)
    measured = _reconcile(data, observed, coverage, errors, result.incomplete)
    if data.delta is not None and (
        errors or coverage.incomplete or result.incomplete or observed.collection_errors
    ):
        mutation = _mutation.Evidence(
            incomplete=(
                "Restore complete import and coverage evidence before mutation.",
            )
        )
    else:
        mutation = _mutation.measure(data, coverage, observed, stage.python, scratch)
    measured = replace(measured, incomplete=measured.incomplete + mutation.incomplete)
    evidence = _evidence(data, stage, result, measured, mutation)
    return Observations(measured, evidence, mutation.findings)
