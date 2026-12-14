"""Generate canonical catalogue bytes from source data without importing a project."""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Mapping
from typing import Any

RESOURCE = "mcp_dispatch/rules.json"
SOURCE = "src/mcp_dispatch/standard/_rules.py"
OWNER = "mcp-dispatch"


def canonical(value: object) -> bytes:
    """Encode records without ASCII escapes, insignificant whitespace or NaNs."""
    text = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return text.encode("utf-8")


def _declarations(source: bytes) -> dict[str, Any]:
    values = {}
    for statement in ast.parse(source).body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
        elif isinstance(statement, ast.AnnAssign):
            target = statement.target
        elif isinstance(statement, ast.Expr) and isinstance(
            statement.value, ast.Constant
        ):
            continue
        else:
            raise ValueError("Use literal rule declarations.")
        if (
            not isinstance(target, ast.Name)
            or target.id in values
            or not statement.value
        ):
            raise ValueError("Declare each rule table once.")
        values[target.id] = ast.literal_eval(statement.value)
    if set(values) != {"LIMITS", "PLANNING", "RULES", "RETIRED"}:
        raise ValueError("Incomplete rule declarations.")
    return values


def _applicability(name: str) -> str:
    family = name.partition(".")[0]
    return {
        "size": "Source modules and functional units",
        "doors": "Public Python interfaces",
        "form": "Distribution and build inputs",
        "layers": "Owned modules and dependencies",
        "tests": "Test inventory and measured runs",
        "legacy": "Projects being brought to standard",
        "slice": "Implementation plans",
    }[family]


def _record(row: tuple[str, ...], controls: dict[str, int]) -> dict[str, object]:
    name, title, requirement, rationale = row
    if not all(isinstance(s, str) and s.strip() for s in row):
        raise ValueError(
            "Each rule needs its identity, title, requirement and rationale."
        )
    if any(type(n) is not int or n <= 0 for n in controls.values()):
        raise ValueError(f"{name} requires positive integer limits.")
    planning = name.startswith("slice.")
    return {
        "id": name,
        "title": title,
        "requirement": requirement.format(**controls),
        "rationale": rationale,
        "applicability": _applicability(name),
        "judge": "check_plan" if planning else "standard.run",
        "check": "check_plan" if planning else name,
        "values": controls,
    }


def _checks(files: Mapping[str, bytes]) -> set[str]:
    """Collect rule literals from enforcement modules, including factored families."""
    names = set()
    for path, data in files.items():
        if not path.startswith("src/mcp_dispatch/standard/") or not path.endswith(
            ".py"
        ):
            continue
        if path in (SOURCE, "src/mcp_dispatch/standard/_catalogue.py"):
            continue
        for node in ast.walk(ast.parse(data)):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                names.add(node.value)
    return names


def _known(name: str, literals: set[str]) -> bool:
    family, _, key = name.partition(".")
    return name in literals or (family in ("legacy", "form") and key in literals)


def build(files: Mapping[str, bytes], version: str) -> bytes:
    """Read the exact candidate's declarations, including historical retirements."""
    tables = _declarations(files[SOURCE])
    limits, plans = tables["LIMITS"], tables["PLANNING"]
    retired = tables["RETIRED"]
    checks = _checks(files)
    active: dict[str, dict[str, object]] = {}
    for row in tables["RULES"]:
        name = row[0]
        if name in active or name in retired:
            raise ValueError(f"Duplicate or retired rule {name}.")
        if name not in plans and not _known(name, checks):
            raise ValueError(f"{name} has no matching check.")
        controls = {"limit": limits[name]} if name in limits else plans.get(name, {})
        active[name] = _record(row, controls)
    if (limits.keys() | plans.keys()) - active.keys():
        raise ValueError("Publish every mechanical limit.")
    for name, successors in retired.items():
        if not isinstance(successors, list) or set(successors) - active.keys():
            raise ValueError(f"Invalid successor for {name}.")
        active[name] = {"id": name, "retired": True, "successors": successors}
    records = [
        {**record, "revision": hashlib.sha256(canonical(record)).hexdigest()}
        for _, record in sorted(active.items())
    ]
    return canonical(
        {"schema": 1, "owner": OWNER, "version": version, "records": records}
    )
