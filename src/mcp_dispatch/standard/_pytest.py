"""Run once under the candidate interpreter as a standalone script.

The controller owns the job file, staged cwd, import paths and output locations.
Only the controller runs the reserved static test or judges the observations.
"""

import json
import os
import sys
from collections.abc import Generator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic
from typing import Any, TextIO

import pytest
from coverage import Coverage

_RESERVED = "tests/test_standard.py"


@dataclass(frozen=True)
class Case:
    id: str
    unit: str | None
    suite: str

    def group(self) -> tuple[bool, str, bool]:
        return self.unit is None, self.unit or "", self.suite == "contract"


def _status(reports: list[pytest.TestReport]) -> tuple[str, str | None]:
    phases = [report.when for report in reports]
    if phases not in (["setup", "call", "teardown"], ["setup", "teardown"]):
        return "error", "Missing or duplicate test phases"
    failures = [r for r in reports if r.failed]
    for failure in failures:
        if failure.when != "call":
            return "error", f"{failure.when} failed"
    if failures:
        return "failed", "test call failed"
    for report in reports:
        if report.skipped:
            if hasattr(report, "wasxfail"):
                return "xfailed", str(report.wasxfail)
            reason = report.longrepr
            detail = str(reason[2]) if isinstance(reason, tuple) else report.when
            return "skipped", detail
    if "call" not in phases:
        return "error", "Missing test call"
    call = reports[1]
    if hasattr(call, "wasxfail"):
        return "xpassed", str(call.wasxfail)
    return "passed", None


class Observer:
    """Track the original inventory separately from the items left by selection."""

    def __init__(
        self,
        stream: TextIO,
        coverage: Coverage,
        owners: Mapping[str, str | None],
        exclude: frozenset[str],
    ) -> None:
        self.stream = stream
        self.coverage = coverage
        self.owners = owners
        self.exclude = exclude
        self.root = Path.cwd()
        self.cases: dict[pytest.Item, Case] = {}
        self.reports: list[pytest.TestReport] = []
        self.active: str | None = None
        self.started: float | None = None

    def emit(self, event: str, **fields: object) -> None:
        line = json.dumps({"event": event, **fields}, allow_nan=False)
        self.stream.write(line + "\n")
        self.stream.flush()

    @pytest.hookimpl(tryfirst=True)
    def pytest_ignore_collect(self, collection_path: Path) -> bool | None:
        if collection_path == self.root / _RESERVED:
            return True
        return None

    def pytest_collectreport(self, report: pytest.CollectReport) -> None:
        if not report.passed:
            self.emit(
                "collection_error",
                file=report.nodeid.partition("::")[0],
                reason=report.outcome,
            )

    def pytest_itemcollected(self, item: pytest.Item) -> None:
        path = item.path.relative_to(self.root).as_posix()
        if path == _RESERVED or path not in self.owners:
            self.emit("collection_error", file=path, reason="Unexpected test file")
            return
        owner = self.owners[path]
        marks = list(item.iter_markers(name="contract"))
        if any(m.args or m.kwargs for m in marks):
            self.emit(
                "collection_error", file=path, reason="contract takes no arguments"
            )
        suite = "contract" if marks else "unit"
        self.cases[item] = Case(
            item.nodeid, owner, "integration" if owner is None else suite
        )

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: pytest.Session) -> None:
        selected = set(session.items)
        self.emit("inventory", cases=[asdict(c) for c in self.cases.values()])
        # A silently removed item is just as absent as an explicit deselection.
        for item, case in self.cases.items():
            if item not in selected and case.unit not in self.exclude:
                self.emit(
                    "result",
                    id=case.id,
                    outcome="deselected",
                    setup=0.0,
                    call=0.0,
                    teardown=0.0,
                    reason="Removed after collection",
                )
        session.items[:] = sorted(
            (
                item
                for item in session.items
                if item in self.cases and self.cases[item].unit not in self.exclude
            ),
            key=lambda item: self.cases[item].group(),
        )

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.nodeid != self.active:
            raise ValueError(f"Unexpected test report for {report.nodeid}")
        self.reports.append(report)

    @pytest.hookimpl(wrapper=True, tryfirst=True)
    def pytest_runtest_protocol(
        self, item: pytest.Item, nextitem: pytest.Item | None
    ) -> Generator[None, object, object]:
        case = self.cases[item]
        if self.started is None:
            self.emit("start", unit=case.unit, suite=case.suite)
            self.started = monotonic()
        self.reports.clear()
        self.active = case.id
        self.coverage.switch_context(case.id)
        response = yield
        self.active = None
        self.coverage.switch_context("")
        outcome, reason = _status(self.reports)
        times = dict.fromkeys(("setup", "call", "teardown"), 0.0)
        for report in self.reports:
            times[report.when] += report.duration
        self.emit("result", id=case.id, outcome=outcome, reason=reason, **times)
        if nextitem is None or self.cases[nextitem].group() != case.group():
            elapsed = monotonic() - self.started
            self.emit("end", unit=case.unit, suite=case.suite, seconds=elapsed)
            self.started = None
            self.coverage.save()
        return response


def _origins(sources: list[str]) -> dict[str, str]:
    roots = {Path(path).name for path in sources}
    return {
        name: str(Path(origin).resolve())
        for name, module in sys.modules.copy().items()
        if name.partition(".")[0] in roots
        and (origin := getattr(module, "__file__", None))
    }


def _output(path: str) -> Path:
    target = Path(path).resolve()
    if (
        not Path(path).is_absolute()
        or target.is_relative_to(Path.cwd())
        or target.exists()
    ):
        raise ValueError(
            f"Expected a fresh absolute output outside the snapshot: {path}"
        )
    return target


def _save(coverage: Coverage, sources: list[str]) -> None:
    """Some suites never import their package. Include untouched files too."""
    coverage.stop()
    observations = coverage.get_data()
    observations.add_arcs({})
    observations.touch_files(
        [
            str(path.resolve())
            for root in sources
            for path in Path(root).rglob("*.py")
            if path.is_file()
        ]
    )
    coverage.save()


def main(job: Mapping[str, Any]) -> int:
    """One collection, with no inherited test filter or project coverage settings."""
    for name in tuple(os.environ):
        if name.startswith(("PYTEST_", "COVERAGE_")):
            del os.environ[name]
    os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    events = _output(job["events"])
    data = _output(job["coverage"])
    if events == data:
        raise ValueError("The events and coverage files need distinct paths.")
    sources = job["sources"]
    coverage = Coverage(
        data_file=str(data), source=sources, branch=True, config_file=False
    )
    coverage.clear_exclude()
    coverage.clear_exclude("partial")
    args = [
        "-q",
        "--continue-on-collection-errors",
        "--import-mode=importlib",
        "--rootdir=.",
        "-o",
        "addopts=",
        "-o",
        "pythonpath=",
        "--ignore=" + _RESERVED,
        "tests",
    ]
    with events.open("x", encoding="utf-8") as stream:
        plugin = Observer(
            stream, coverage, job["owners"], frozenset(job.get("exclude", ()))
        )
        sys.path[:0] = job["paths"]
        coverage.start()
        try:
            code = pytest.main(args, plugins=[plugin, *job.get("plugins", ())])
        finally:
            _save(coverage, sources)
        plugin.emit("finish", exit=int(code), origins=_origins(sources))
    return int(code)


if __name__ == "__main__":
    sys.exit(main(json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))))
