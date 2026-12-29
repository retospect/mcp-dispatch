"""Read the installed development guides and verify the wheel's rule catalogue."""

import base64
import csv
import hashlib
import json
import runpy
import tomllib
from importlib import metadata, resources
from pathlib import Path
from typing import Any

GUIDES = ("plugin", "host", "package", "spec", "testing")
_OWNER = "mcp-dispatch"
_CATALOGUE = "mcp_dispatch/rules.json"
_FIELDS = {"id", "title", "requirement", "rationale", "applicability", "judge", "check"}
_REPAIR = "Reinstall the locked mcp-dispatch wheel with its rule catalogue and RECORD."


def _canonical(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def _editable_catalogue(package: Path) -> tuple[str, bytes] | None:
    """Build the rule catalogue from live source in an editable checkout."""
    standard = package / "standard"
    if (
        package.parent.name != "src"
        or not (standard / "_catalogue.py").is_file()
        or not (standard / "_rules.py").is_file()
    ):
        return None
    root = package.parent.parent
    pyproject = root / "pyproject.toml"
    if not pyproject.is_file():
        return None
    project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    version = project.get("version")
    if project.get("name") != _OWNER or not isinstance(version, str) or not version:
        return None
    generator = runpy.run_path(str(standard / "_catalogue.py"))
    files = {
        p.relative_to(root).as_posix(): p.read_bytes() for p in standard.glob("*.py")
    }
    return version, generator["build"](files, version)


def _is_editable(distribution: metadata.Distribution) -> bool:
    raw = distribution.read_text("direct_url.json")
    if not raw:
        return False
    try:
        info = json.loads(raw)
    except ValueError:
        return False
    return bool(isinstance(info, dict) and (info.get("dir_info") or {}).get("editable"))


def _installed() -> tuple[str, bytes]:
    """Resolve metadata beside this module so another distribution cannot shadow it."""
    package = Path(__file__).resolve().parent
    found = list(metadata.distributions(name=_OWNER, path=[str(package.parent)]))
    if not found:
        if editable := _editable_catalogue(package):
            return editable
        raise ValueError("Missing distribution metadata.")
    if len(found) != 1:
        raise ValueError("Ambiguous distribution metadata.")
    distribution = found[0]
    if not distribution.read_text("RECORD"):
        if _is_editable(distribution) and (editable := _editable_catalogue(package)):
            return editable
        raise ValueError("Missing RECORD.")
    (entry,) = (item for item in distribution.files or () if str(item) == _CATALOGUE)
    path = package / "rules.json"
    if (
        path.is_symlink()
        or entry.locate() != path
        or not entry.hash
        or entry.hash.mode != "sha256"
    ):
        raise ValueError("Invalid catalogue entry in RECORD.")
    data = path.read_bytes()
    digest = (
        base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
    )
    if entry.hash.value != digest or entry.size != len(data):
        raise ValueError("Catalogue does not match RECORD.")
    return distribution.version, data


def _validate(record: dict[str, Any]) -> None:
    content = record.copy()
    revision = content.pop("revision")
    if revision != hashlib.sha256(_canonical(content)).hexdigest():
        raise ValueError("Incorrect rule revision.")
    if not isinstance(content["id"], str) or not content["id"].strip():
        raise ValueError("Missing rule ID.")
    if content.get("retired") is True:
        targets = content["successors"]
        if set(content) != {"id", "retired", "successors"} or not isinstance(
            targets, list
        ):
            raise ValueError("Invalid retirement record.")
        return
    if content.keys() != _FIELDS | {"values"} or not all(
        isinstance(content[key], str) and content[key].strip() for key in _FIELDS
    ):
        raise ValueError("Incomplete rule fields.")
    values = content["values"]
    if not isinstance(values, dict) or not all(
        key and type(value) is int and value > 0 for key, value in values.items()
    ):
        raise ValueError("Invalid rule values.")


def _records(version: str, data: bytes) -> dict[str, dict[str, Any]]:
    catalogue = json.loads(data)
    if not isinstance(catalogue, dict) or _canonical(catalogue) != data:
        raise ValueError("Expected canonical JSON.")
    records = catalogue.pop("records")
    if (
        catalogue != {"owner": _OWNER, "version": version, "schema": 1}
        or type(catalogue["schema"]) is not int
        or not version
    ):
        raise ValueError("Wrong catalogue owner, version or schema.")
    if not isinstance(records, list) or not records:
        raise ValueError("No rules in the catalogue.")
    index: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("Invalid rule.")
        _validate(record)
        name = record["id"]
        if index and name <= next(reversed(index)):
            raise ValueError("Expected unique sorted rule IDs.")
        index[name] = record
    for record in records:
        for name in record.get("successors", ()):
            if name not in index or index[name].get("retired"):
                raise ValueError("Invalid rule successor.")
    return index


def _catalogue() -> dict[str, dict[str, Any]]:
    try:
        return _records(*_installed())
    except (
        csv.Error,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RecursionError,
        metadata.PackageNotFoundError,
    ) as exc:
        raise OSError(f"{_CATALOGUE} unavailable or invalid. {_REPAIR}") from exc


def guide(name: str = "plugin") -> str:
    """Read one installed topic without loading a host or the development tools."""
    if name not in GUIDES:
        raise ValueError(f"Unknown guide {name!r}.")
    folder = resources.files("mcp_dispatch") / "agent_instructions"
    try:
        text = (folder / f"{name}.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise OSError(f"Missing or invalid guide {name!r}. {_REPAIR}") from exc
    if name == "package":
        names = [name for name, row in _catalogue().items() if not row.get("retired")]
        text += "\n## Available rule IDs\n\n" + "\n".join(f"- {n}" for n in names)
    return text


def rule(name: str) -> str:
    """Show one exact identity, including a retirement without following it."""
    key = name.removeprefix(_OWNER + "/")
    row = _catalogue().get(key)
    if row is None:
        raise ValueError(
            f"Unknown rule {name!r}. List IDs with mcp-dispatch guide package."
        )
    lines = [f"{_OWNER}/{key}", f"Revision {row['revision']}"]
    if row.get("retired"):
        lines.append("Retired.")
        lines.extend(f"Successor {_OWNER}/{item}" for item in row["successors"])
    else:
        lines.extend(
            [
                row["title"],
                row["requirement"],
                "Rationale",
                row["rationale"],
                "Applies to",
                row["applicability"],
                f"Judge {row['judge']}",
                f"Check {row['check']}",
            ]
        )
        lines.extend(f"{field} = {value}" for field, value in row["values"].items())
    return "\n".join(lines)
