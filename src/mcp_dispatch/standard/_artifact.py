"""Verify one pure Python wheel and its installation without importing it."""

import hashlib
import os
import stat
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from types import MappingProxyType
from zipfile import BadZipFile, ZipFile, ZipInfo

from ._inputs import _DIRECTORY, _disk_file, _safe
from ._records import Breach

type Files = Mapping[str, bytes]
type Origins = Mapping[str, str]


@dataclass(frozen=True)
class Artifact:
    """Every installed path is checked against this exact archive, even after cleanup."""

    breaches: tuple[Breach, ...]
    digest: str
    modules: Origins
    resources: Origins
    _hashes: Mapping[str, bytes]


def _problem(path: str, action: str) -> Breach:
    return Breach("form.layout", None, path, "", None, None, f"{path} {action}")


def _valid(path: str) -> bool:
    return _safe(path) and not any(c in path for c in ("\\", ":", "\0"))


def _destinations(
    files: Files, roots: frozenset[str], errors: list[Breach]
) -> dict[str, str]:
    """An import root src/pkg gives the path pkg in site-packages."""
    origins = {}
    packages = set()
    for root in sorted(roots):
        package = root.rpartition("/")[2]
        if not _valid(root) or not package.isidentifier():
            errors.append(_problem(root, "Use a project-relative Python package root."))
            continue
        if package in packages or any(root.startswith(r + "/") for r in roots):
            errors.append(_problem(root, "Assign each package to one disjoint root."))
            continue
        packages.add(package)
        if root + "/__init__.py" not in files:
            errors.append(_problem(root, "Supply the package initializer."))
        for path in files:
            if path.startswith(root + "/"):
                if not _valid(path):
                    errors.append(_problem(path, "Use a project-relative file path."))
                    continue
                origins[package + path[len(root) :]] = path
    if not roots:
        errors.append(_problem("", "Provide the project's import roots."))
    return origins


def _expected(
    files: Files,
    roots: frozenset[str],
    generated: Files,
    errors: list[Breach],
) -> tuple[dict[str, str], dict[str, str], dict[str, bytes]]:
    modules = {}
    resources = {}
    hashes = {}
    seen = set()
    for name, path in _destinations(files, roots, errors).items():
        hashes[name] = hashlib.sha256(files[path]).digest()
        if name.endswith(".py"):
            key = name.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
            if key in seen:
                errors.append(_problem(path, f"Keep only one source of module {key}."))
            seen.add(key)
            modules[name] = path
        else:
            resources[name] = path
    for name, content in generated.items():
        if not _valid(name) or name in hashes or name.endswith(".py"):
            errors.append(_problem(name, "Declare a unique generated data path."))
            continue
        resources[name] = name
        hashes[name] = hashlib.sha256(content).digest()
    return modules, resources, hashes


def _member(info: ZipInfo, seen: set[str], errors: list[Breach]) -> bool:
    """Check every raw name, including directories and metadata, before reading."""
    path = info.orig_filename.removesuffix("/")
    if not _valid(path) or info.orig_filename != info.filename:
        errors.append(_problem(path, "Use a canonical relative wheel path."))
        return False
    if path in seen:
        errors.append(_problem(path, "Include this wheel path exactly once."))
        return False
    seen.add(path)
    kind = stat.S_IFMT(info.external_attr >> 16)
    if kind and kind != (stat.S_IFDIR if info.is_dir() else stat.S_IFREG):
        errors.append(_problem(path, "Replace this wheel entry with a regular file."))
        return False
    return not info.is_dir()


def _archive(data: bytes, errors: list[Breach]) -> dict[str, bytes]:
    seen: set[str] = set()
    hashes = {}
    with ZipFile(BytesIO(data)) as archive:
        for info in archive.infolist():
            if _member(info, seen, errors):
                with archive.open(info) as stream:
                    digest = hashlib.sha256()
                    while block := stream.read(65536):
                        digest.update(block)
                    hashes[info.filename] = digest.digest()
    return hashes


def _metadata(path: str) -> bool:
    top, _, name = path.partition("/")
    return top.endswith(".dist-info") and bool(name)


def _compare(
    actual: Mapping[str, bytes],
    expected: Mapping[str, bytes],
    origins: Origins,
    errors: list[Breach],
) -> None:
    for name in sorted(expected.keys() - actual.keys()):
        errors.append(_problem(origins[name], f"Include {name} in the wheel."))
    for name in sorted(expected.keys() & actual.keys()):
        if expected[name] != actual[name]:
            errors.append(
                _problem(origins[name], f"Build {name} from the verified input.")
            )
    metadata = {p.partition("/")[0] for p in actual if _metadata(p)}
    if len(metadata) > 1:
        errors.append(_problem(sorted(metadata)[1], "Supply only one distribution."))
    for name in sorted(actual.keys() - expected.keys()):
        if not _metadata(name) or name.endswith(".py"):
            errors.append(
                _problem(name, "Remove this unowned output or declare its origin.")
            )


def verify(
    files: Files,
    roots: frozenset[str],
    wheel: Path,
    *,
    generated: Files | None = None,
) -> Artifact:
    """Compare every file under each root plus wheel-relative generated data."""
    data = wheel.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    errors: list[Breach] = []
    modules, resources, expected = _expected(files, roots, generated or {}, errors)
    try:
        actual = _archive(data, errors)
    except (BadZipFile, RuntimeError, EOFError, ValueError, zlib.error):
        errors.append(_problem(wheel.name, "Rebuild a readable, unencrypted wheel."))
        actual = {}
    else:
        _compare(actual, expected, modules | resources, errors)
    return Artifact(
        tuple(errors),
        digest,
        MappingProxyType(modules),
        MappingProxyType(resources),
        MappingProxyType(actual),
    )


def _extra(directory: int, package: str, artifact: Artifact) -> list[Breach]:
    """Inspect only owned packages, leaving unrelated dependency files alone."""
    issues = []

    def unreadable(error: OSError) -> None:
        raise error

    for folder, dirs, files, parent in os.fwalk(
        package, dir_fd=directory, onerror=unreadable
    ):
        for name in dirs + files:
            path = f"{folder}/{name}"
            if path in artifact._hashes:
                continue
            mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                continue
            if (
                stat.S_ISREG(mode)
                and folder.endswith("/__pycache__")
                and name.endswith(".pyc")
            ):
                continue
            issues.append(_problem(path, "Remove the file absent from the wheel."))
    return issues


def _contents(artifact: Artifact, directory: int) -> list[Breach]:
    issues = []
    for name, expected in sorted(artifact._hashes.items()):
        try:
            content = _disk_file(directory, name)
        except (OSError, ValueError):
            issues.append(_problem(name, "Install this regular file from the wheel."))
            continue
        if _metadata(name) and name.partition("/")[2] == "RECORD":
            continue
        if hashlib.sha256(content).digest() != expected:
            issues.append(_problem(name, "Restore the verified wheel bytes."))
    return issues


def installed(artifact: Artifact, site: Path) -> tuple[Breach, ...]:
    """Verify installed bytes, allowing the installer to regenerate RECORD."""
    if artifact.breaches:
        return artifact.breaches
    try:
        directory = os.open(site, _DIRECTORY)
    except OSError:
        return (_problem("", "Provide a readable site-packages directory."),)
    try:
        issues = _contents(artifact, directory)
        for package in sorted({p.partition("/")[0] for p in artifact.modules}):
            try:
                issues.extend(_extra(directory, package, artifact))
            except OSError:
                issues.append(
                    _problem(package, "Restore the installed package directory.")
                )
    finally:
        os.close(directory)
    return tuple(issues)
