"""Generate canonical catalogue bytes from source data without importing a project."""

from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Iterator, Mapping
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


def _literal(value: ast.expr) -> Any:
    """Check keys before literal_eval discards earlier declarations."""
    for node in ast.walk(value):
        if not isinstance(node, ast.Dict):
            continue
        seen = set()
        for key in node.keys:
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                raise ValueError("Give each rule table entry a literal string key.")
            if key.value in seen:
                raise ValueError(f"Duplicate rule table key {key.value}.")
            seen.add(key.value)
    return ast.literal_eval(value)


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
        values[target.id] = _literal(statement.value)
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


def _emissions(module: str, tree: ast.Module) -> Iterator[tuple[str, ast.expr | None]]:
    """Read breach constructors and their factored call sites, never skip lists."""
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        prefix = ""
        limit: ast.expr | None = None
        match module, node.func:
            case _, ast.Name(id="Breach"):
                key, _, _, _, _, limit, _ = node.args
                if isinstance(key, ast.Name) and module in {"_coverage", "_ruff"}:
                    yield from _rows(module, tree, key, limit)
            case "_size", ast.Name(id="excess"):
                key, _, _, limit = node.args
            case "_measurement", ast.Name(id="_clock"):
                _, _, limit, key = node.args
            case "_legacy", ast.Name(id="_problem"):
                prefix, key = "legacy.", node.args[0]
            case ("_form" | "_version", ast.Name(id="issue")) | (
                _,
                ast.Attribute(value=ast.Name(id="_form"), attr="issue"),
            ):
                prefix, key = "form.", node.args[0]
            case _:
                continue
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            yield prefix + key.value, limit


def _rows(
    module: str, tree: ast.Module, check: ast.Name, limit: ast.expr
) -> Iterator[tuple[str, ast.expr]]:
    """Coverage and Ruff feed their breach constructors from local tables."""
    field = "minimum" if module == "_coverage" else "limit"
    if check.id != "check" or not isinstance(limit, ast.Name) or limit.id != field:
        raise ValueError(f"Emit the check and threshold from the table in {module}.")
    for node in ast.walk(tree):
        match module, node:
            case "_coverage", ast.For(
                target=ast.Tuple(
                    elts=[_, ast.Name(id="check"), _, ast.Name(id="minimum")]
                ),
                iter=ast.Tuple(elts=rows),
            ):
                index = 1
            case "_ruff", ast.Assign(
                targets=[ast.Name(id="_RULES")], value=ast.Dict(values=rows)
            ):
                index = 0
            case _:
                continue
        for row in rows:
            if not isinstance(row, ast.Tuple) or len(row.elts) != index + 3:
                raise ValueError(f"Check the enforcement table in {module}.")
            yield ast.literal_eval(row.elts[index]), row.elts[-1]


def _lookup(node: ast.expr) -> str | None:
    match node:
        case ast.Subscript(
            value=ast.Name(id="LIMITS"), slice=ast.Constant(value=str(key))
        ):
            return key
    return None


def _bindings(tree: ast.Module) -> dict[str, str]:
    aliases = {}
    for statement in tree.body:
        match statement:
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                if name == "LIMITS" or name in aliases:
                    raise ValueError(f"Remove the override of {name}.")
                if key := _lookup(value):
                    aliases[name] = key
    return aliases


def _imports_limits(tree: ast.Module) -> bool:
    return any(
        name.name == "LIMITS" and name.asname is None
        for node in tree.body
        if isinstance(node, ast.ImportFrom)
        and node.level == 1
        and node.module == "_rules"
        for name in node.names
    )


def _checks(files: Mapping[str, bytes]) -> tuple[set[str], set[str]]:
    """An enforced threshold must use the LIMITS entry for its own check."""
    names: set[str] = set()
    thresholds: set[str] = set()
    for path, data in files.items():
        directory, _, filename = path.rpartition("/")
        if directory != SOURCE.rpartition("/")[0] or not filename.endswith(".py"):
            continue
        module = filename[:-3]
        if module in {"_rules", "_catalogue"}:
            continue
        tree = ast.parse(data)
        aliases = _bindings(tree)
        for key, limit in _emissions(module, tree):
            names.add(key)
            if limit is None or (
                isinstance(limit, ast.Constant) and limit.value in (0, None)
            ):
                continue
            reference = (
                aliases.get(limit.id) if isinstance(limit, ast.Name) else _lookup(limit)
            )
            if reference != key or not _imports_limits(tree):
                raise ValueError(f"Enforce {key} with its own limit.")
            thresholds.add(key)
    return names, thresholds


def _planning(plans: dict[str, dict[str, int]]) -> None:
    fields = {"source_lines", "test_lines"}
    if (
        plans.keys() != {"slice.full", "slice.short"}
        or plans["slice.full"].keys() != fields | {"source_median"}
        or plans["slice.short"].keys() != fields
    ):
        raise ValueError("Supply the required fields for both planning records.")


def build(files: Mapping[str, bytes], version: str) -> bytes:
    """Read the exact candidate's declarations, including historical retirements."""
    tables = _declarations(files[SOURCE])
    limits, plans = tables["LIMITS"], tables["PLANNING"]
    retired = tables["RETIRED"]
    _planning(plans)
    checks, thresholds = _checks(files)
    if limits.keys() != thresholds:
        raise ValueError(
            f"Reconcile enforced limits {sorted(limits.keys() ^ thresholds)}."
        )
    active: dict[str, dict[str, object]] = {}
    for row in tables["RULES"]:
        name = row[0]
        if name in active or name in retired:
            raise ValueError(f"Duplicate or retired rule {name}.")
        if name not in plans and name not in checks:
            raise ValueError(f"{name} has no matching check.")
        controls = {"limit": limits[name]} if name in limits else plans.get(name, {})
        active[name] = _record(row, controls)
    if missing := (checks | plans.keys()) - active.keys():
        raise ValueError(f"Publish the missing rules {sorted(missing)}.")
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
