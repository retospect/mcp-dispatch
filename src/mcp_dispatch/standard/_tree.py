"""Read one project snapshot as data, including every Python file below a source root."""

import ast
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from . import _doors, _form, _legacy
from ._exports import undeclared
from ._inputs import Snapshot
from ._layers import layers
from ._owners import Layout, assign, normalized, strings
from ._records import Breach
from ._size import _counts, sizes
from ._source import Source, definitions


@dataclass(frozen=True)
class Tree:
    snapshot: Snapshot
    form: _form.Form
    roots: frozenset[str]
    layout: Layout
    sources: Mapping[str, Source]
    tests: Mapping[str, ast.Module]
    inventory: _doors.Inventory
    legacy: _legacy.Rules
    breaches: tuple[Breach, ...]
    unreadable: Mapping[str, str]
    counts: Mapping[str, int]


def _setting(table: Mapping[str, Any], path: str) -> object:
    value: object = table
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def _locations(files: _form.Files, issues: list[Breach]) -> frozenset[str]:
    roots = {
        "src/" + path.split("/")[1]
        for path in files
        if path.startswith("src/")
        and path.count("/") >= 2
        and path.endswith((".py", "/py.typed"))
    }
    try:
        table = tomllib.loads(files.get("pyproject.toml", b"").decode())
    except (ValueError, RecursionError):
        return frozenset(roots)
    packages = _setting(table, "tool.hatch.build.targets.wheel.packages")
    if strings(packages):
        for name in packages:
            if location := normalized(name):
                roots.add(location)
            else:
                issues.append(
                    _form.issue(
                        "layout",
                        "pyproject.toml",
                        name,
                        "Choose a package inside the tree.",
                    )
                )
    prefixes = _setting(table, "tool.setuptools.packages.find.where")
    if strings(prefixes):
        for folder in prefixes:
            if base := normalized(folder):
                roots.update(
                    p.rsplit("/", 1)[0]
                    for p in files
                    if p.startswith(base + "/")
                    and p.endswith("/__init__.py")
                    and p.count("/") == base.count("/") + 2
                )
    return frozenset(roots)


def _paths(
    files: _form.Files, roots: frozenset[str], issues: list[Breach]
) -> dict[str, str]:
    found: dict[str, str] = {}
    for path in sorted(files):
        if not path.endswith(".py"):
            continue
        parents = [root for root in roots if path.startswith(root + "/")]
        if not parents and not path.startswith("src/"):
            continue
        if len(parents) != 1:
            issues.append(
                _form.issue(
                    "layout", path, "", "Place the file under one typed package root."
                )
            )
            continue
        root = parents[0]
        name = root.split("/")[-1] + path[len(root) : -3].replace("/", ".")
        name = name.removesuffix(".__init__")
        if name in found:
            issues.append(
                _form.issue(
                    "layout",
                    path,
                    name,
                    f"Resolve the ambiguous import with {found[name]}.",
                )
            )
        elif not all(p.isidentifier() for p in name.split(".")):
            issues.append(
                _form.issue("layout", path, name, "Use an importable module name.")
            )
        else:
            found[name] = path
    return found


def _syntax(
    files: _form.Files, paths: set[str], issues: list[Breach]
) -> dict[str, tuple[str, ast.Module]]:
    parsed = {}
    for path in sorted(paths):
        try:
            text = files[path].decode("utf-8-sig")
            parsed[path] = text, ast.parse(text, path)
        except (ValueError, SyntaxError, RecursionError) as error:
            line = getattr(error, "lineno", 1)
            issues.append(
                _form.issue(
                    "parse",
                    path,
                    str(line),
                    f"Fix the source at line {line} ({error}).",
                )
            )
    return parsed


def _inventory(
    form: _form.Form,
    roots: frozenset[str],
    sources: Mapping[str, Source],
    fault: str,
    skipped: dict[str, str],
) -> _doors.Inventory:
    if fault:
        inv = _doors.Inventory(None, MappingProxyType({}), ())
    else:
        inv = _doors.inventory(
            sources,
            roots=frozenset(root.split("/")[-1] for root in roots),
            scripts=form.project.get("scripts"),
            entry_points=form.project.get("entry-points"),
        )
    if inv.rows is None:
        path = fault or inv.breaches[0].file
        for check in (
            "doors.documented",
            "doors.typed",
            "report.doors",
            "size.forwarder",
        ):
            skipped[check] = path
    return inv


def _layout(
    form: _form.Form,
    paths: dict[str, str],
    tests: frozenset[str],
    skipped: dict[str, str],
    issues: list[Breach],
) -> Layout:
    name = form.project.get("name")
    options = form.standard
    layout = assign(name if isinstance(name, str) else "", options or {}, paths, tests)
    if options is not None:
        issues.extend(layout.breaches)
    if layout.levels is None:
        skipped["layers.listed"] = skipped["layers.down"] = "pyproject.toml"
    return layout


def _missing(
    files: set[str],
    test_paths: frozenset[str],
    parsed: set[str],
    skipped: dict[str, str],
) -> str:
    broken = files - parsed
    if broken:
        for check in (
            "size.file",
            "size.function",
            "size.complexity",
            "size.parameters",
            "size.inheritance",
            "size.unit",
            "layers.down",
        ):
            skipped[check] = min(broken)
    if test_paths - parsed:
        skipped["tests.docstring"] = min(test_paths - parsed)
    return min(broken, default="")


def _metadata_root(root: str, sources: Mapping[str, Source]) -> bool:
    """A legacy initializer with just a docstring and version exports nothing."""
    source = sources.get(root.rsplit("/", 1)[-1])
    if source is None or source.file != f"{root}/__init__.py":
        return False
    match source.tree.body:
        case [
            ast.Expr(value=ast.Constant(value=str())),
            ast.Assign(
                targets=[ast.Name(id="__version__")],
                value=ast.Constant(value=str()),
            ),
        ]:
            return True
    return False


def read(snapshot: Snapshot, *, prior_release: bool = False) -> Tree:
    """Discover paths before parsing so a syntax error cannot erase ownership."""
    files = snapshot.files
    issues = list(snapshot.breaches)
    roots = _locations(files, issues)
    form = _form.inspect(files, roots)
    paths = _paths(files, roots, issues)
    test_paths = frozenset(
        p for p in files if p.startswith("tests/") and p.endswith(".py")
    )
    skipped = dict(form.unreadable)
    bad = min((i.file for i in issues if i.file.endswith(".py")), default="")
    layout = _layout(form, paths, test_paths, skipped, issues)
    parsed = _syntax(files, set(paths.values()) | set(test_paths), issues)
    missing = _missing(set(paths.values()), test_paths, set(parsed), skipped)
    tests = {p: parsed[p][1] for p in sorted(test_paths & parsed.keys())}
    sources = {
        m: Source(p, layout.sources.get(p, ""), *parsed[p])
        for m, p in paths.items()
        if p in parsed
    }
    bad = bad or missing or skipped.get("report.doors", "")
    # Only the previous tagged distribution can predate explicit exports.
    # Retain all sources, submodule exports, scripts and plugin entry points.
    required = roots
    if prior_release and form.standard is None:
        required = frozenset(r for r in roots if not _metadata_root(r, sources))
    inventory = _inventory(form, required, sources, bad, skipped)
    rules, faults = _legacy.parse(form.standard or {})
    counts = {s.file: _counts(s.text)[0][-1] for s in sources.values()}
    issues.extend(layers(sources, layout))
    return Tree(
        snapshot,
        form,
        roots,
        layout,
        MappingProxyType(sources),
        MappingProxyType(tests),
        inventory,
        rules,
        tuple(issues) + form.breaches + inventory.breaches + faults,
        MappingProxyType(skipped),
        MappingProxyType(counts),
    )


def unconfigured(tree: Tree) -> bool:
    """Missing configuration is different from a missing or unreadable project."""
    data = tree.snapshot.files.get("pyproject.toml")
    if data is None or tree.form.standard is not None:
        return False
    try:
        tool = tomllib.loads(data.decode()).get("tool", {})
    except (ValueError, RecursionError):
        return False
    dispatch = tool.get("mcp-dispatch", {}) if isinstance(tool, dict) else None
    return isinstance(dispatch, dict) and "standard" not in dispatch


def _original(tree: Tree) -> bool:
    if tree.snapshot.revision is None or not unconfigured(tree):
        return False
    if tree.inventory.rows is not None or not tree.inventory.breaches:
        return False
    roots = set(tree.roots) | {"src"}
    if tree.snapshot.breaches:
        data = tomllib.loads(tree.snapshot.files["pyproject.toml"].decode())
        folders = _setting(data, "tool.setuptools.packages.find.where")
        if strings(folders):
            roots.update(p for f in folders if (p := normalized(f)))
    return not any(
        issue.file == root
        or issue.file.startswith(root + "/")
        or root.startswith(issue.file + "/")
        for issue in tree.snapshot.breaches
        for root in roots
    )


def _missing_lists(tree: Tree) -> frozenset[str]:
    omitted = frozenset(
        root
        for root in tree.roots
        if (source := tree.sources.get(root.rsplit("/", 1)[-1])) is not None
        and source.file == f"{root}/__init__.py"
        and undeclared(source)
    )
    missing = {f"{root}/__init__.py" for root in omitted}
    for fault in tree.inventory.breaches:
        if fault.check != "doors.literal" or fault.file not in missing:
            return frozenset()
    return omitted


def entry_evidence(base: Tree, head: Tree) -> list[Breach]:
    """Read only prior file findings, never rows for either comparison."""
    if not head.legacy.files or head.inventory.rows is None or not _original(base):
        return []
    omitted = _missing_lists(base)
    if not omitted:
        return []
    # Keep every original source, literal export and project entry. Relax
    # only the requirement that the affected roots provide a list.
    declared = _inventory(base.form, base.roots - omitted, base.sources, "", {})
    if declared.rows is None:
        return []
    paths = {
        path
        for path in head.legacy.files
        if path in head.counts and head.counts[path] <= base.counts.get(path, 0)
    }
    names = frozenset(root.rsplit("/", 1)[-1] for root in omitted)
    possible = _doors.possible_exports(base.sources, names)
    if possible is None:
        return []
    issues = [b for b in declared.breaches if b.file in paths]
    for name, source in base.sources.items():
        if source.file in paths and name not in names:
            public = declared.public[name] | possible
            issues.extend(
                b for b in sizes(source, public) if b.check == "size.forwarder"
            )
    return issues


def docstrings(tree: Tree, changed: Mapping[str, frozenset[int]]) -> list[Breach]:
    issues = []
    for path, module in tree.tests.items():
        lines = changed.get(path)
        if not lines:
            continue
        for name, node in definitions(module):
            if (
                isinstance(node, ast.ClassDef)
                or not node.name.startswith("test")
                or ast.get_docstring(node)
            ):
                continue
            start = (
                node.decorator_list[0].lineno if node.decorator_list else node.lineno
            )
            if any(start <= n <= (node.end_lineno or start) for n in lines):
                issues.append(
                    Breach(
                        "tests.docstring",
                        tree.layout.tests.get(path),
                        path,
                        name,
                        None,
                        None,
                        f"{path} Document what {name} verifies.",
                    )
                )
    return issues
