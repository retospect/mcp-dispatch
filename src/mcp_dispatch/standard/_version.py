"""Compare development requirements and a worker-selected release baseline."""

import re
from collections.abc import Mapping

from ._form import PROJECT, Form, headings, issue
from ._records import Breach

_UPGRADING = "docs/upgrading.md"


def pin(base: Form, head: Form) -> list[Breach]:
    """The dispatch distribution itself has an external checker pin."""
    if base.major is None or head.major is None or head.major >= base.major:
        return []
    return [
        issue(
            "pin",
            PROJECT,
            "dependency-groups",
            f"Keep mcp-dispatch[dev] at major {base.major} or higher, found {head.major}.",
        )
    ]


def _next(previous: str, required: str) -> str:
    if required == "none":
        return previous
    change = ("major", "minor", "patch").index(required)
    parts = previous.split(".")
    parts[change] = str(int(parts[change]) + 1)
    parts[change + 1 :] = ["0"] * (2 - change)
    return ".".join(parts)


def _upgrade(files: Mapping[str, bytes], major: str) -> list[Breach]:
    expected = re.compile(rf"(?<![.\w])v?{major}(?:\.(?:0(?:\.0)?|x))?(?![.\w])")
    try:
        if any(expected.search(h) for h in headings(files.get(_UPGRADING, b""))):
            return []
    except UnicodeDecodeError:
        return [issue("parse", _UPGRADING, "", "Use UTF-8 text.")]
    fix = f"Add a heading for major {major} and describe how to upgrade."
    return [issue("upgrading", _UPGRADING, "", fix)]


def bump(
    head: Form, files: Mapping[str, bytes], previous: str, required: str
) -> list[Breach]:
    """Accept the old version during development or the exact next version."""
    if "form.bump" in head.unreadable:
        return []
    target = _next(previous, required)
    issues = _upgrade(files, target.split(".")[0]) if required == "major" else []
    if head.project.get("version") not in (previous, target):
        fix = f"Keep version {previous}."
        if required != "none":
            fix = (
                f"Keep {previous} until release or use the {required} version {target}."
            )
        issues.append(issue("bump", PROJECT, "version", fix))
    return issues
