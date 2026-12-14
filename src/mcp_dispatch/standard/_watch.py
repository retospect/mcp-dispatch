"""Supervise the isolated pytest process and retain its observations across stops."""

import json
import os
import signal
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import mkdtemp
from time import monotonic, sleep
from types import MappingProxyType
from typing import Any, cast

from ._measurement import (
    _OUTCOMES,
    STATIC_ID,
    Case,
    Key,
    Result,
    Run,
    Suite,
    _seconds,
    remaining,
)

_SCRIPT = Path(__file__).resolve().with_name("_pytest.py")
_POLL = 0.02
_BAD_EVENT = (ValueError, KeyError, TypeError, RecursionError, OverflowError, OSError)


@dataclass(frozen=True)
class Observed:
    run: Run
    origins: Mapping[str, str]
    data: tuple[Path, ...]
    seconds: float
    incomplete: tuple[str, ...]


def _environment(python: Path, folder: Path) -> dict[str, str]:
    paths = os.environ.get("PATH", os.defpath).split(os.pathsep)
    env = {
        "HOME": str(folder),
        "TMPDIR": str(folder),
        "PATH": os.pathsep.join([str(python.parent), *filter(os.path.isabs, paths)]),
        "UV_OFFLINE": "1",
        "HF_HUB_OFFLINE": "1",
    }
    for key in ("FASTEMBED_CACHE_PATH", "UV_CACHE_DIR"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


def _case(row: dict[str, Any], owners: Mapping[str, str | None]) -> Case:
    case = Case(**row)
    if (
        not isinstance(case.id, str)
        or case.id.partition("::")[0] == STATIC_ID.partition("::")[0]
    ):
        raise ValueError("Invalid pytest ID")
    owner = owners[case.id.partition("::")[0]]
    allowed = ("integration",) if owner is None else ("unit", "contract")
    if case.unit != owner or case.suite not in allowed:
        raise ValueError("Unexpected pytest owner or suite")
    return case


def _result(row: dict[str, Any]) -> Result:
    _seconds(row["setup"], row["call"], row["teardown"])
    result = Result(**row)
    if result.outcome not in _OUTCOMES or result.outcome == "missing":
        raise ValueError("Invalid outcome")
    if result.reason is not None and not isinstance(result.reason, str):
        raise ValueError("Invalid reason")
    return result


@dataclass
class _Ledger:
    owners: Mapping[str, str | None]
    cases: dict[str, Case] = field(default_factory=dict)
    results: dict[str, Result] = field(default_factory=dict)
    suites: dict[Key, Suite] = field(default_factory=dict)
    errors: set[str] = field(default_factory=set)
    origins: dict[str, str] = field(default_factory=dict)
    data: list[Path] = field(default_factory=list)
    incomplete: list[str] = field(default_factory=list)

    def observed(self, started: float) -> Observed:
        run = Run(
            tuple(self.cases.values()),
            tuple(self.results.values()),
            tuple(self.suites.values()),
            tuple(sorted(self.errors)),
        )
        return Observed(
            run,
            MappingProxyType(self.origins),
            tuple(self.data),
            monotonic() - started,
            tuple(self.incomplete),
        )


def _order(key: Key) -> tuple[bool, str, bool]:
    unit, suite = key
    return unit is None, unit or "", suite == "contract"


class _Attempt:
    """One process. A retry may only run owners untouched by preceding attempts."""

    def __init__(self, ledger: _Ledger) -> None:
        self.ledger = ledger
        self.exclude = {unit for unit, _ in ledger.suites if unit is not None}
        self.collected = False
        self.groups: set[Key] = set()
        self.reported: set[str] = set()
        self.active: Key | None = None
        self.previous: Key | None = None
        self.began = 0.0
        self.budget = float("inf")
        self.offset = 0
        self.exit: int | None = None

    def _inventory(self, rows: list[dict[str, Any]]) -> None:
        if self.collected or not isinstance(rows, list):
            raise ValueError("Expected one inventory")
        items = (_case(r, self.ledger.owners) for r in rows)
        cases = {case.id: case for case in items}
        if len(cases) != len(rows):
            raise ValueError("Duplicate pytest ID")
        if self.exclude and cases != self.ledger.cases:
            raise ValueError("Inventory changed after a stop")
        self.ledger.cases = cases
        self.groups = {
            (c.unit, c.suite) for c in cases.values() if c.unit not in self.exclude
        }
        self.collected = True

    def _start(self, key: Key) -> None:
        if self.active or key not in self.groups:
            raise ValueError("Unexpected suite")
        if self.previous and _order(key) <= _order(self.previous):
            raise ValueError("Suite repeated or out of order")
        unit, _ = key
        if unit is not None:
            first = self.ledger.suites.get((unit, "unit"))
            self.budget = remaining(first.seconds if first else 0)
        else:
            self.budget = float("inf")
        self.active = key
        self.began = monotonic()

    def _record(self, result: Result) -> None:
        case = self.ledger.cases[result.id]
        if result.id in self.reported or case.unit in self.exclude:
            raise ValueError("Repeated result")
        if result.outcome == "deselected":
            if self.active or self.previous:
                raise ValueError("Late deselection")
        elif self.active != (case.unit, case.suite):
            raise ValueError("Test reported outside its suite")
        # A future sibling may already have reported a deselection on collection.
        if self.ledger.results.get(result.id, result) != result:
            raise ValueError("Selection changed after a stop")
        self.ledger.results[result.id] = result
        self.reported.add(result.id)

    def _finish(self, code: int, origins: dict[str, str]) -> None:
        if self.active or type(code) is not int or code not in (0, 1, 5):
            raise ValueError("Abnormal pytest exit")
        if not isinstance(origins, dict) or not all(
            isinstance(path, str) and os.path.isabs(path) for path in origins.values()
        ):
            raise ValueError("Invalid import origins")
        if code == 5 and any(
            self.ledger.results[key].outcome != "deselected" for key in self.reported
        ):
            raise ValueError("Unexpected empty suite")
        if (
            code == 1
            and not self.ledger.errors
            and not any(
                self.ledger.results[key].outcome in ("failed", "error")
                for key in self.reported
            )
        ):
            raise ValueError("Unexplained pytest failure")
        self.ledger.origins.update(origins)
        self.exit = code

    def _event(self, row: dict[str, Any]) -> None:
        if not isinstance(row, dict) or self.exit is not None:
            raise ValueError("Unexpected pytest event")
        kind = row.pop("event")
        if kind == "collection_error" and isinstance(row["file"], str):
            self.ledger.errors.add(row["file"])
        elif kind == "inventory":
            self._inventory(row["cases"])
        elif not self.collected:
            raise ValueError("Missing inventory")
        elif kind == "start":
            self._start((row["unit"], row["suite"]))
        elif kind == "result":
            self._record(_result(row))
        elif kind == "end" and self.active == (row["unit"], row["suite"]):
            elapsed = _seconds(row["seconds"])
            if elapsed >= self.budget:
                self.ledger.incomplete.append(f"Safety stop during {self.active}")
            self.ledger.suites[self.active] = Suite(*self.active, elapsed)
            self.previous, self.active = self.active, None
        elif kind == "finish":
            self._finish(row["exit"], row["origins"])
        else:
            raise ValueError("Unexpected pytest event")

    def read(self, events: Path, done: bool) -> None:
        if not events.exists() and not done and not self.offset:
            return
        if events.is_symlink() or not events.is_file():
            raise ValueError("Missing pytest events")
        with events.open("rb") as stream:
            if os.fstat(stream.fileno()).st_size < self.offset:
                raise ValueError("Truncated pytest events")
            stream.seek(self.offset)
            while line := stream.readline():
                if not done and not line.endswith(b"\n"):
                    break
                self._event(json.loads(line))
                self.offset = stream.tell()
                if self.active and self.budget == 0:
                    break

    def interrupt(self, reason: str) -> None:
        self.ledger.incomplete.append(reason)
        if self.active:
            elapsed = monotonic() - self.began
            self.ledger.suites[self.active] = Suite(*self.active, elapsed, reason)
        else:
            self.ledger.errors.add("")

    def supervise(self, process: subprocess.Popen[bytes], events: Path) -> bool:
        while True:
            status = process.poll()
            self.read(events, status is not None)
            left = self.budget - (monotonic() - self.began) if self.active else _POLL
            if self.active and left <= 0:
                if self.budget:
                    self.interrupt(f"Safety stop during {self.active}")
                unit = self.active[0]
                return any(
                    c.unit != unit
                    and c.unit not in self.exclude
                    and (c.unit, c.suite) not in self.ledger.suites
                    and c.id not in self.ledger.results
                    for c in self.ledger.cases.values()
                )
            if status is not None:
                if self.exit != status:
                    raise ValueError("Missing or mismatched pytest exit")
                return False
            sleep(min(left, _POLL))


def _stop(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS can return EPERM instead of ESRCH for a group exiting concurrently.
        try:
            process.wait(timeout=0.1)
        except subprocess.TimeoutExpired:
            process.kill()
            raise


def _launch(
    python: Path,
    project: Path,
    job: Mapping[str, object],
    folder: Path,
    attempt: _Attempt,
) -> bool:
    events, data = folder / "events.jsonl", folder / "coverage.data"
    arguments = dict(
        job, events=str(events), coverage=str(data), exclude=sorted(attempt.exclude)
    )
    config = folder / "job.json"
    config.write_text(json.dumps(arguments), encoding="utf-8")
    with subprocess.Popen(
        [python, "-I", _SCRIPT, config],
        cwd=project,
        env=_environment(python, folder),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    ) as process:
        try:
            retry = attempt.supervise(process, events)
        except _BAD_EVENT as exc:
            detail = (
                str(exc)
                if type(exc) is ValueError
                else "Missing or malformed pytest observations"
            )
            attempt.interrupt(detail)
            retry = False
        finally:
            if process.returncode is None:
                _stop(process)
    if not data.is_symlink() and data.is_file() and data.stat().st_size:
        attempt.ledger.data.append(data)
    elif attempt.exit is not None:
        attempt.interrupt("Missing coverage data")
    return retry


def watch(
    python: Path, project: Path, job: Mapping[str, object], scratch: Path
) -> Observed:
    """Run behavioral tests once, preserving completed evidence across safety stops."""
    started = monotonic()
    owners = dict(cast(Mapping[str, str | None], job["owners"]))
    ledger = _Ledger(owners)
    while True:
        folder = Path(mkdtemp(dir=scratch.resolve()))
        if not _launch(
            Path(os.path.abspath(python)),
            project,
            dict(job, owners=owners),
            folder,
            _Attempt(ledger),
        ):
            return ledger.observed(started)
