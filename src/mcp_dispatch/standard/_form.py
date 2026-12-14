"""Read distribution metadata and check the package without importing it."""

import ast
import re
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import Version

from ._records import Breach

type Files = Mapping[str, bytes]
type Table = Mapping[str, Any]

PROJECT = "pyproject.toml"
_STATIC = "tests/test_standard.py"
_DISPATCH = "mcp-dispatch"
_REQUIRED = (
    PROJECT,
    "uv.lock",
    "README.md",
    "CHANGELOG.md",
    "LICENSE",
    "AGENTS.md",
    _STATIC,
)
STATIC_TEST = r'''from pathlib import Path
from mcp_dispatch.standard import run

def test_standard() -> None:
    """The package passes the static checks of the standard."""
    report = run(Path(__file__).parent.parent, measured=False)
    assert not report.breaches, "\n".join(b.text for b in report.breaches)
'''


@dataclass(frozen=True)
class Form:
    """Parsed project and standard tables plus the consumer's development pin."""

    project: Table
    standard: Table | None
    breaches: tuple[Breach, ...]
    unreadable: Mapping[str, str]
    major: int | None = None


def issue(rule: str, file: str, symbol: str, fix: str) -> Breach:
    where = f"{file} {symbol}" if symbol else file
    return Breach(f"form.{rule}", None, file, symbol, None, None, f"{where} {fix}")


def _metadata(key: str, fix: str) -> Breach:
    return issue("pyproject", PROJECT, key, fix)


def _matches(data: bytes) -> bool:
    try:
        tree = ast.parse(data.decode("utf-8-sig"))
        return ast.dump(tree) == ast.dump(ast.parse(STATIC_TEST))
    except (ValueError, SyntaxError, RecursionError):
        return False


def _layout(files: Files, roots: frozenset[str]) -> Iterator[Breach]:
    required = set(_REQUIRED)
    for root in roots:
        required.update((f"{root}/__init__.py", f"{root}/py.typed"))
    if not any(path.startswith("src/") for path in roots):
        yield issue("layout", "src/", "", "Add a typed import package here.")
    for path in sorted(required.difference(files)):
        yield issue("layout", path, "", "Add the missing file.")
    if _STATIC in files and not _matches(files[_STATIC]):
        yield issue(
            "layout", _STATIC, "", f"Use the exact static test below.\n{STATIC_TEST}"
        )


def _read(files: Files, path: str, errors: list[Breach]) -> Table | None:
    if path not in files:
        return None
    try:
        return tomllib.loads(files[path].decode())
    except (ValueError, RecursionError) as exc:
        errors.append(issue("parse", path, "", f"Repair the TOML ({exc})."))
        return None


def _table(value: Any) -> Table:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _string(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _references(project: Table, files: Files) -> Iterator[Breach]:
    for key in ("name", "version", "description", "requires-python"):
        if not _string(project.get(key)):
            yield _metadata(key, "Supply a nonempty string under [project].")
    readme = project.get("readme")
    path = _string(readme) or _string(_table(readme).get("file"))
    if path not in files:
        yield _metadata("readme", f"Name an existing file in the project ({path!r}).")
    license_ = project.get("license")
    if not (_string(license_) or _string(_table(license_).get("text"))):
        if _string(_table(license_).get("file")) not in files:
            yield _metadata("license", "Specify the licence or its file.")
    patterns = _list(project.get("license-files"))
    if not patterns:
        yield _metadata("license-files", "List the project's licence files.")
    for pattern in patterns:
        glob = _string(pattern)
        if not glob or not any(PurePosixPath("/", p).match("/" + glob) for p in files):
            yield _metadata("license-files", f"Match an existing file with {glob!r}.")


def _markers(tool: Table) -> bool:
    pytest = _table(tool.get("pytest"))
    options = _table(pytest.get("ini_options", pytest))
    markers = options.get("markers", [])
    entries = markers.splitlines() if isinstance(markers, str) else _list(markers)
    return any(_string(m).partition(":")[0].strip() == "contract" for m in entries)


def _standard(tool: Table, errors: list[Breach]) -> Table | None:
    if not _markers(tool):
        errors.append(
            _metadata(
                "markers", "Register the pytest contract marker without arguments."
            )
        )
    dispatch = _table(tool.get(_DISPATCH))
    standard = dispatch.get("standard")
    if isinstance(standard, dict):
        return standard
    key = "tool.mcp-dispatch.standard"
    if "standard" in dispatch:
        errors.append(issue("parse", PROJECT, key, "Use a table here."))
    else:
        errors.append(_metadata(key, f"Add [{key}]."))
    return None


def _names(value: Any) -> bool:
    return isinstance(value, dict) and all(_string(s) for s in value.values())


def _project(data: Table, errors: list[Breach], skipped: dict[str, str]) -> Table:
    project = dict(_table(data.get("project")))
    for key in ("scripts", "entry-points"):
        value = project.get(key, {})
        if key == "scripts" and _names(value):
            continue
        if (
            key == "entry-points"
            and isinstance(value, dict)
            and all(map(_names, value.values()))
        ):
            continue
        errors.append(_metadata(key, "Declare strings in each entry point table."))
        skipped["report.doors"] = PROJECT
        del project[key]
    return project


def _requirements(entries: Any) -> list[Requirement]:
    return [
        Requirement(_string(item))
        for item in _list(entries)
        if not isinstance(item, dict)
    ]


def _lowest(req: Requirement) -> int | None:
    """Include older requirements spanning multiple majors when comparing pins."""
    spec = req.specifier
    if spec.is_unsatisfiable():
        return None
    candidates = {0}
    for bound in spec:
        major = Version(bound.version.removesuffix(".*")).major
        candidates.update((major, major + 1))
    for major in sorted(candidates):
        if not spec.is_disjoint(SpecifierSet(f"=={major}.*")):
            return major
    return None


def _pinned(req: Requirement) -> bool:
    lower = _lowest(req)
    return lower is not None and req.specifier.is_subset(SpecifierSet(f"=={lower}.*"))


def _tools(extra: list[Requirement], errors: list[Breach]) -> None:
    for name in ("ruff", "pytest", "coverage"):
        entries = [
            r for r in extra if canonicalize_name(r.name) == name and not r.marker
        ]
        if len(entries) == 1 and _pinned(entries[0]):
            if name != "ruff" or re.fullmatch(
                r"==[0-9]+(?:\.[0-9]+)*", str(entries[0].specifier)
            ):
                continue
        how = "to an exact version" if name == "ruff" else "to one major"
        errors.append(
            _metadata("project.optional-dependencies.dev", f"Pin {name} {how}.")
        )


def _locked(lock: Table, name: str) -> str:
    matches = [
        _string(row.get("version"))
        for row in _list(lock.get("package"))
        if isinstance(row, dict) and canonicalize_name(_string(row.get("name"))) == name
    ]
    return matches[0] if len(matches) == 1 else ""


def _consumer(
    reqs: list[Requirement],
    dev: list[Requirement],
    lock: Table | None,
    errors: list[Breach],
) -> int | None:
    pins = [r for r in dev if "dev" in r.extras and not r.marker]
    if len(pins) != 1 or not _pinned(pins[0]):
        errors.append(
            _metadata(
                "dependency-groups",
                "Pin mcp-dispatch[dev] to one major in a development group.",
            )
        )
    if lock is not None:
        version = _locked(lock, _DISPATCH)
        if not version or not all(Version(version) in r.specifier for r in reqs):
            errors.append(
                issue(
                    "pyproject",
                    "uv.lock",
                    _DISPATCH,
                    "Resolve all dispatch requirements to one compatible version.",
                )
            )
    return _lowest(pins[0]) if pins else None


def _dependencies(
    data: Table, project: Table, lock: Table | None, errors: list[Breach]
) -> int | None:
    groups = _table(data.get("dependency-groups"))
    extras = _table(project.get("optional-dependencies"))
    try:
        dev = [
            r
            for group in groups.values()
            for r in _requirements(group)
            if canonicalize_name(r.name) == _DISPATCH
        ]
        runtime = [
            r
            for group in (project.get("dependencies"), *extras.values())
            for r in _requirements(group)
            if canonicalize_name(r.name) == _DISPATCH
        ]
        if canonicalize_name(_string(project.get("name"))) != _DISPATCH:
            return _consumer(dev + runtime, dev, lock, errors)
        if dev or runtime:
            errors.append(
                _metadata("dependencies", "Remove dispatch's self-dependency.")
            )
        _tools(_requirements(extras.get("dev")), errors)
    except (ValueError, RecursionError) as exc:
        errors.append(
            _metadata(
                "dependencies", f"Repair the requirement or locked version ({exc})."
            )
        )
    return None


def headings(data: bytes) -> Iterator[str]:
    """Read Markdown heading text, excluding examples inside fenced blocks."""
    fence = ""
    for line in data.decode().splitlines():
        if fence:
            if line.strip().startswith(fence) and not line.strip().strip(fence[0]):
                fence = ""
        elif start := re.match(r" {0,3}(`{3,}|~{3,})", line):
            fence = start[1]
        elif heading := re.match(r" {0,3}#{1,6}\s+(.+)", line):
            yield heading[1]


def _literals(data: bytes) -> Iterator[Any]:
    try:
        tree = ast.parse(data.decode("utf-8-sig"))
    except (ValueError, SyntaxError, RecursionError):
        return  # The source parser owns syntax diagnostics.
    for node in tree.body:
        if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(
            node.value, ast.Constant
        ):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "__version__" for t in targets):
                yield node.value.value


def _version(
    project: Table, files: Files, roots: frozenset[str], lock: Table | None
) -> Iterator[Breach]:
    version = project.get("version")
    if not isinstance(version, str) or not re.fullmatch(
        r"[0-9]+\.[0-9]+\.[0-9]+", version
    ):
        yield issue(
            "version", PROJECT, "version", "Set the version to MAJOR.MINOR.PATCH."
        )
        return
    fix = f"Match the project version {version}."
    name = canonicalize_name(_string(project.get("name")))
    if lock is not None and name and _locked(lock, name) != version:
        yield issue("version", "uv.lock", name, fix)
    if "CHANGELOG.md" in files:
        try:
            matches = (
                re.match(
                    r"\s*(?:Release\s+)?\[?v?([0-9]+\.[0-9]+\.[0-9]+)(?![.\w+-])", h
                )
                for h in headings(files["CHANGELOG.md"])
            )
            if next((m[1] for m in matches if m), None) != version:
                yield issue("version", "CHANGELOG.md", "first version heading", fix)
        except UnicodeDecodeError:
            yield issue("parse", "CHANGELOG.md", "", "Use UTF-8 text.")
    prefix = tuple(root + "/" for root in roots)
    for path in sorted(files):
        if path.startswith(prefix) and path.endswith(".py"):
            if any(value != version for value in _literals(files[path])):
                yield issue("version", path, "__version__", fix)


def inspect(files: Files, roots: frozenset[str]) -> Form:
    """Check all independent inputs, even when a required file cannot be read."""
    errors = list(_layout(files, roots))
    data = _read(files, PROJECT, errors)
    lock = _read(files, "uv.lock", errors)
    skipped: dict[str, str] = {}
    if data is None:
        for key in (
            "form.pyproject",
            "form.version",
            "form.pin",
            "form.bump",
            "form.upgrading",
            "report.doors",
        ):
            skipped[key] = PROJECT
        return Form({}, None, tuple(errors), skipped)
    if lock is None:
        skipped["form.version"] = "uv.lock"
    if "CHANGELOG.md" not in files:
        skipped["form.version"] = "CHANGELOG.md"
    project = _project(data, errors, skipped)
    standard = _standard(_table(data.get("tool")), errors)
    errors.extend(_references(project, files))
    major = _dependencies(data, project, lock, errors)
    errors.extend(_version(project, files, roots, lock))
    return Form(project, standard, tuple(errors), skipped, major)
