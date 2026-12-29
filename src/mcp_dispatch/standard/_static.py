"""Combine independent static results for the current snapshot and its baselines."""

import ast
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from . import _diff, _doors, _inputs, _legacy, _version
from ._inheritance import inheritance
from ._measurement import Measurement
from ._records import Breach, Report
from ._ruff import ruff_sizes
from ._size import sizes, unit_sizes
from ._tree import Tree, docstrings, entry_evidence, read, unconfigured

_BASE = (
    "legacy.added",
    "legacy.grew",
    "form.pin",
    "tests.diff-coverage",
    "tests.docstring",
    "tests.mutation",
    "report.doors",
)
_MEASURED = (
    "tests.failed",
    "tests.slow",
    "tests.floor",
    "tests.unit-time",
    "tests.total-time",
    "tests.diff-coverage",
    "tests.mutation",
)
_GENERATED = frozenset({"src/mcp_dispatch/rules.json", "mcp_dispatch/rules.json"})
type Skip = Mapping[str, str | float | None]


@dataclass(frozen=True)
class Comparison:
    head: Tree
    base: Tree | None
    delta: _diff.Delta | None
    previous: tuple[str, Tree] | None
    history: _inputs.ReleaseHistory = field(default_factory=_inputs.ReleaseHistory)


@dataclass(frozen=True)
class Observations:
    measured: Measurement
    evidence: Mapping[str, object]
    findings: tuple[Breach, ...] = ()


def shipped(tree: Tree) -> frozenset[str]:
    roots = tuple(root + "/" for root in tree.roots)
    return frozenset(p for p in tree.snapshot.files if p.startswith(roots)) | _GENERATED


def compare(root: Path, base: str | None) -> Comparison:
    head = read(_inputs.snapshot(root))
    history = _inputs.release(root, current=head.snapshot)
    tag = history.previous
    older = None
    if base is not None:
        snapshot = _inputs.snapshot(root, base)
        older = read(
            snapshot, prior_release=tag is not None and snapshot.revision == tag[1]
        )
    delta = None
    if older:
        delta = _diff.compare(
            older.snapshot,
            head.snapshot,
            shipped=shipped(older) | shipped(head),
            sources=frozenset(older.layout.sources) | frozenset(head.layout.sources),
        )
    previous = None
    if tag:
        version, revision = tag
        prior = (
            older
            if older and older.snapshot.revision == revision
            else read(_inputs.snapshot(root, revision), prior_release=True)
        )
        previous = version, prior
    return Comparison(head, older, delta, previous, history)


def _code(source: ast.Module) -> str:
    """Ignore version declarations when distinguishing a patch from a version edit."""
    nodes = []
    for node in source.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            if (
                isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == "__version__"
            ):
                continue
        nodes.append(node)
    return ast.dump(ast.Module(body=nodes, type_ignores=[]))


def _functional(tree: Tree) -> dict[str, object]:
    assets: dict[str, object] = {
        p: tree.snapshot.files[p] for p in shipped(tree) if p in tree.snapshot.files
    }
    for source in tree.sources.values():
        assets[source.file] = _code(source.tree)
    for name in ("requires-python", "dependencies", "optional-dependencies"):
        assets[name] = tree.form.project.get(name)
    return assets


def classification(old: Tree, head: Tree) -> str | None:
    changes = _doors.changes(old.inventory, head.inventory)
    if changes is None:
        return None
    if changes["removed"] or changes["changed"]:
        return "major"
    if changes["added"]:
        return "minor"
    return "patch" if _functional(old) != _functional(head) else "none"


def _checks(tree: Tree) -> list[Breach]:
    issues = [
        *tree.breaches,
        *inheritance(tree.sources),
        *unit_sizes(tree.sources.values()),
    ]
    for name, source in tree.sources.items():
        public = tree.inventory.public.get(name, frozenset())
        for issue in sizes(source, public):
            if issue.check != "size.forwarder" or tree.inventory.rows is not None:
                issues.append(issue)
        issues.extend(ruff_sizes(source))
    return issues


def _state(tree: Tree, issues: list[Breach]) -> _legacy.State:
    return _legacy.State(
        tree.legacy, tree.counts, tuple(issues), tree.form.standard is not None
    )


def _generated(head: Tree, issues: list[Breach], skipped: dict[str, str]) -> None:
    if head.snapshot.tracked is None:
        skipped["form.generated"] = "unreadable Git index"
    else:
        for path in sorted(head.snapshot.tracked & _GENERATED):
            issues.append(
                Breach(
                    "form.generated",
                    None,
                    path,
                    "",
                    None,
                    None,
                    f"{path} Keep generated output outside Git.",
                )
            )


def _differences(
    data: Comparison, issues: list[Breach], skipped: dict[str, str]
) -> str | None:
    head, base = data.head, data.base
    if base and data.delta:
        issues.extend(docstrings(head, data.delta.lines))
        issues.extend(_version.pin(base.form, head.form))
        if base.inventory.rows is None:
            skipped.setdefault(
                "report.doors", "unreadable " + base.unreadable["report.doors"]
            )
    else:
        for rule in _BASE:
            skipped.setdefault(rule, "no base")
    _generated(head, issues, skipped)
    if data.previous:
        version, prior = data.previous
        required = classification(prior, head)
        if required is not None and "form.bump" not in skipped:
            issues.extend(
                _version.bump(head.form, head.snapshot.files, version, required)
            )
            return required
        problem = head.unreadable.get("report.doors") or prior.unreadable.get(
            "report.doors", "pyproject.toml"
        )
        reason = "unreadable " + problem
    else:
        reason = "no release tag"
    for check in ("form.bump", "form.upgrading"):
        skipped.setdefault(check, reason)
    return None


def _units(tree: Tree) -> tuple[Mapping[str, object], ...]:
    sizes_by_owner: Counter[str] = Counter()
    for path, owner in tree.layout.sources.items():
        sizes_by_owner[owner] += tree.counts.get(path, 0)
    return tuple(
        MappingProxyType(
            {
                "id": owner,
                "source_lines": count,
                "unit_seconds": None,
                "total_seconds": None,
                "line_coverage": None,
                "branch_coverage": None,
                "diff_coverage": None,
            }
        )
        for owner, count in sorted(sizes_by_owner.items())
    )


def _skips(skipped: dict[str, str], decision: _legacy.Decision) -> tuple[Skip, ...]:
    rows: list[Skip] = [
        MappingProxyType(
            {"check": name, "unit": None, "reason": reason, "measured": None}
        )
        for name, reason in skipped.items()
    ]
    for (name, unit), value in decision.skipped.items():
        rows.append(
            MappingProxyType(
                {"check": name, "unit": unit, "reason": "legacy", "measured": value}
            )
        )
    return tuple(
        sorted(rows, key=lambda item: (str(item["check"]), str(item["unit"] or "")))
    )


def _order(issue: Breach) -> tuple[str, ...]:
    return issue.check, issue.unit or "", issue.file, issue.symbol, issue.text


def report(
    data: Comparison, standard: str, observed: Observations | None = None
) -> Report:
    head, base = data.head, data.base
    issues = _checks(head)
    skipped = {k: "unreadable " + v for k, v in head.unreadable.items()}
    bump = _differences(data, issues, skipped)
    if observed:
        issues.extend(observed.measured.breaches)
    else:
        for rule in _MEASURED:
            skipped.setdefault(rule, "not measured")
    before = None
    if base:
        original = _checks(base)
        if not data.previous or unconfigured(data.previous[1]):
            original.extend(entry_evidence(base, head))
        before = _state(base, original)
    decision = _legacy.apply(
        _state(head, issues),
        before,
        measured=observed is not None,
        unreadable=frozenset(head.unreadable.values()),
    )
    return Report(
        standard,
        base.snapshot.revision if base else None,
        tuple(sorted(decision.breaches, key=_order)),
        tuple(sorted(observed.findings, key=_order)) if observed else (),
        _skips(skipped, decision),
        data.delta.changed if data.delta else None,
        head.inventory.rows,
        _doors.changes(base.inventory, head.inventory) if base else None,
        bump,
        observed.measured.units if observed else _units(head),
        observed.measured.tests if observed else (),
        observed.evidence if observed else None,
    )


def identifier() -> str:
    """Fingerprint the checker itself, independently of the files under review."""
    from ._form import _literals

    initializer = Path(__file__).resolve().parents[1] / "__init__.py"
    (version,) = _literals(initializer.read_bytes())
    return f"mcp-dispatch=={version}"


def release_inputs(data: Comparison) -> Mapping[str, object]:
    """Retain the actual predecessor separately from the development base."""
    head = data.head
    previous = data.previous
    before = previous[1].snapshot.files if previous else {}
    names = shipped(head) | (shipped(previous[1]) if previous else frozenset())
    resources = tuple(
        sorted(
            path
            for path in names
            if not path.endswith(".py")
            and before.get(path) != head.snapshot.files.get(path)
        )
    )
    return MappingProxyType(
        {
            "name": head.form.project.get("name"),
            "version": head.form.project.get("version"),
            "tag": "v" + previous[0] if previous else None,
            "revision": previous[1].snapshot.revision if previous else None,
            "excluded_distribution_tags": data.history.excluded,
            "uncertain_tag": data.history.uncertain,
            "changed_resources": resources,
        }
    )
