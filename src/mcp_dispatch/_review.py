"""One installed measurement and its package or release evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tomllib
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import fields, is_dataclass
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from typing import Any

from mcp_dispatch._baseline import complete, history, verification

type Data = dict[str, Any]
_KEY = "MCP_DISPATCH_OBSERVATIONS"


def check_options(parser: argparse.ArgumentParser, *, default_group: str) -> None:
    """Add package and release options to a parser with --host and --group."""
    parser.set_defaults(default_group=default_group)
    parser.add_argument("mode", nargs="?", choices=("package", "release"))
    parser.add_argument("--root", type=Path, help="directory containing pyproject.toml")
    parser.add_argument("--base", help="development comparison revision")
    parser.add_argument("--wheel", type=Path, help="built wheel for release checks")
    parser.add_argument(
        "--initial-release",
        action="store_true",
        help="worker decision for a first release without a prior tag",
    )


def _encode(value: Any) -> Data:
    if is_dataclass(value) and not isinstance(value, type):
        return {f.name: getattr(value, f.name) for f in fields(value)}
    if isinstance(value, Mapping):
        return dict(value)
    raise TypeError("Unexpected report value.")


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _selection(root: Path, args: argparse.Namespace) -> Data | None:
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    project = config.get("project", {})
    settings = config.get("tool", {}).get("mcp-dispatch", {})
    configured = settings.get("group", args.default_group)
    group = args.group or configured
    host = args.host or settings.get("host")
    provider = settings.get("scenarios")
    groups = project.get("entry-points", {})
    entries = groups.get(group, {})
    required = any(groups.get(g) for g in (args.default_group, configured))
    if required and not entries:
        raise ValueError("Select the declared plugin group.")
    if not (host or entries or provider or project.get("name") == "mcp-dispatch"):
        return None
    return {
        "host": host,
        "group": group,
        "provider": provider,
        "mode": args.mode,
        "distribution": project.get("name"),
        "entries": entries,
    }


@contextmanager
def _observe(selection: Data | None, folder: Path) -> Iterator[None]:
    previous = os.environ.pop(_KEY, None)
    if selection:
        os.environ[_KEY] = json.dumps({**selection, "output": str(folder)})
    try:
        yield
    finally:
        os.environ.pop(_KEY, None)
        if previous is not None:
            os.environ[_KEY] = previous


def _trace(row: Data) -> str:
    record = {key: row[key] for key in ("case", "capability", "trace")}
    data = json.dumps(
        record,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return "sha256:" + _digest(data.encode())


def _match(record: Data, tests: dict[str, str]) -> list[Data]:
    keys = [tuple(k) for k in record["expected"]]
    if not keys or len(set(keys)) != len(keys):
        raise ValueError("Provide unique, nonempty scenario IDs.")
    pending = dict.fromkeys(keys)
    rows = []
    for row in record["rows"]:
        if row["outcome"] not in ("passed", "failed", "incomplete"):
            raise ValueError("Invalid scenario outcome.")
        key = (row["capability"], row["case"])
        test = row["test"]
        if key not in pending or (record["assigned"] and record["assigned"] != test):
            raise ValueError("Unexpected or duplicate scenario result.")
        pending.pop(key)
        if test is not None and tests.get(test) != "passed":
            raise ValueError("Restore the passing test linked to this workflow.")
        if row["outcome"] == "passed" and (
            not row["trace"] or not all(t["outcomes"] for t in row["trace"])
        ):
            raise ValueError("Assert at least one observed outcome.")
        if (
            row["evidence"] != _trace(row)
            or row["duration"] < 0
            or row["selected"] is not True
        ):
            raise ValueError("Invalid scenario evidence.")
        rows.append(row)
    for capability, case in pending:
        rows.append(
            dict(
                capability=capability,
                case=case,
                selected=True,
                test=record["assigned"],
                duration=None,
                outcome="incomplete",
                reason="No result received.",
                evidence=None,
            )
        )
    return rows


def _workflows(folder: Path, tests: dict[str, str], problems: list[str]) -> list[Data]:
    try:
        plan = json.loads((folder / "plan").read_text(encoding="utf-8"))
        if plan["problems"]:
            problems.append(
                "Correct the installed scenario provider, host registration or examples."
            )
        path = folder / "observed"
        record = (
            json.loads(path.read_text(encoding="utf-8")) if path.is_file() else plan
        )
        if any(plan[k] != record[k] for k in ("expected", "assigned")):
            raise ValueError("Scenario plan changed during execution.")
        if record["problems"]:
            problems.append(
                "Run the declared workflows with isolated fixtures and repair failures."
            )
        rows = _match(record, tests)
        successful = {
            r["capability"]
            for r in rows
            if r["outcome"] == "passed"
            and any(
                answer["status"] in ("read", "committed")
                for step in r["trace"]
                for answer in step["outcomes"]
            )
        }
        if {r["capability"] for r in rows} - successful:
            problems.append(
                "Provide a successful installed workflow for each capability."
            )
        return rows
    except (OSError, ValueError, TypeError, KeyError):
        problems.append("Restore a complete, verified installed scenario ledger.")
        return []


def _validate(
    report: Any, args: argparse.Namespace, problems: list[str]
) -> dict[str, str]:
    evidence = report.evidence or {}
    tests = {row["id"]: row["outcome"] for row in report.tests}
    if (
        not tests
        or len(tests) != len(report.tests)
        or tuple(tests) != evidence.get("collected")
    ):
        problems.append("Collect and complete the full installed test inventory once.")
    if evidence.get("incomplete"):
        problems.append("Resolve all missing standard measurements.")
    if args.mode == "release":
        if not complete(report):
            problems.append(
                "Supply the reserved test, per-unit measurements and artifact origins."
            )
        if evidence.get("wheel_digest") != _digest(args.wheel.read_bytes()):
            problems.append("Measure the identical wheel selected for release.")
        if (
            set(tests.values()) != {"passed"}
            or not report.units
            or report.door_list is None
        ):
            problems.append("Complete every required test and public inventory.")
        for item in report.skipped:
            if args.initial_release and item["reason"] in ("no base", "no release tag"):
                continue
            problems.append(f"Supply release evidence for {item['check']}.")
    return tests


def _surface_coverage(folder: Path) -> Data | None:
    """Report registered actions and skills not exercised by installed scenarios."""
    path = folder / "observed"
    if not path.is_file():
        path = folder / "plan"
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    registered = record.get("registered")
    if not isinstance(registered, Mapping):
        return None
    exercised = record.get("exercised") or {}
    seen_actions = set(exercised.get("actions", ()))
    seen_skills = set(exercised.get("skills", ()))
    reg_actions = list(registered.get("actions", ()))
    reg_skills = list(registered.get("skills", ()))
    return {
        "registered_actions": reg_actions,
        "registered_skills": reg_skills,
        "unexercised_actions": sorted(a for a in reg_actions if a not in seen_actions),
        "unexercised_skills": sorted(s for s in reg_skills if s not in seen_skills),
    }


def _attach_surface(result: Data, surface: Data | None) -> None:
    if surface is None:
        return
    result["surface"] = surface
    advisories: list[str] = []
    if surface["unexercised_actions"]:
        advisories.append(
            "Unexercised actions: " + ", ".join(surface["unexercised_actions"])
        )
    if surface["unexercised_skills"]:
        advisories.append(
            "Unexercised skills: " + ", ".join(surface["unexercised_skills"])
        )
    result["advisories"] = advisories


def _measure(args: argparse.Namespace, root: Path, folder: Path) -> Data:
    from mcp_dispatch.standard import run

    start = monotonic()
    selection = _selection(root, args)
    problems: list[str] = []
    with _observe(selection, folder):
        report = run(root, base=args.base, measured=True, wheel=args.wheel)
    tests = _validate(report, args, problems)
    cases = _workflows(folder, tests, problems) if selection else []
    capabilities = sorted({r["capability"] for r in cases})
    previous = history(args, capabilities, report, problems)
    evidence = report.evidence or {}
    inputs = {
        "snapshot": evidence.get("inventory_digest"),
        "base": report.base,
        "previous": previous,
        "lock": evidence.get("lock_digest"),
        "providers": evidence.get("providers", {}),
        "verification": verification(args, report, problems),
        "wheel": evidence.get("wheel_digest"),
        "tools": {
            "checker": report.standard,
            **{name: version(name) for name in ("pytest", "coverage", "ruff")},
        },
        "host": selection,
        "capabilities": capabilities,
        "catalogue": _catalogue_digest(),
    }
    result = _result(inputs, report, cases, problems, args.mode)
    _attach_surface(result, _surface_coverage(folder) if selection else None)
    result["evidence"]["wall_seconds"] = round(monotonic() - start, 3)
    return result


def _result(
    inputs: Data,
    report: Any,
    cases: list[Data],
    problems: list[str],
    mode: str,
) -> Data:
    failures = [b.text for b in report.breaches]
    failures.extend(
        f"Repair {r['capability']}/{r['case']}."
        for r in cases
        if r["outcome"] == "failed"
    )
    if any(r["outcome"] == "incomplete" for r in cases):
        problems.append("Complete missing scenario runs.")
    verdict = "fail" if failures else "incomplete" if problems else "pass"
    return {
        "schema": 1,
        "mode": mode,
        "verdict": verdict,
        "inputs": inputs,
        "standard": report,
        "scenarios": cases,
        "problems": failures + problems,
        "evidence": {
            "inventory": inputs["snapshot"],
            "wheel": inputs["wheel"],
        },
    }


def _catalogue_digest() -> str:
    from mcp_dispatch._guides import _installed, _records

    release, contents = _installed()
    _records(release, contents)
    return _digest(contents)


def check(args: argparse.Namespace) -> int:
    """Measure a package or release from check_options and print a JSON result."""
    if getattr(args, "mode", None) not in ("package", "release"):
        print("Choose check package or check release.", file=sys.stderr)
        return 2
    if (args.mode == "release") != bool(args.wheel) or (
        args.initial_release and args.mode != "release"
    ):
        print("Supply --wheel only and always for check release.", file=sys.stderr)
        return 2
    if args.mode == "release" and not args.base and not args.initial_release:
        print(
            "Supply --base or the worker's --initial-release decision.", file=sys.stderr
        )
        return 2
    try:
        root = (args.root or Path.cwd()).resolve(strict=True)
        with TemporaryDirectory(prefix="dispatch-check-") as directory:
            result = _measure(args, root, Path(directory))
        print(json.dumps(result, default=_encode, allow_nan=False))
        return 0 if result["verdict"] == "pass" else 1
    except ImportError:
        print("Install mcp-dispatch[dev] from the project lock.", file=sys.stderr)
    except Exception as exc:
        detail = f": {exc}" if str(exc) else ""
        print(
            f"Cannot measure package ({type(exc).__name__}{detail})."
            " Check the root, lock, wheel and tool installation.",
            file=sys.stderr,
        )
    return 2
