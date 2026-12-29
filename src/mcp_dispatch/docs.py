"""Google-style docstrings, read into the parts the help prints.

Only the docstring is read, never a comment: what an action's author writes
in a comment block below the docstring cannot reach an assistant.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field

__all__ = ["Doc", "parse"]

_SECTIONS = {
    "Args": "args",
    "Arguments": "args",
    "Returns": "returns",
    "Example": "example",
    "Examples": "example",
}
#: sections of a Google docstring that help does not print. They are read as
#: sections all the same, so that their text is not taken for the end of the
#: section before them.
_UNPRINTED = (
    "Attributes", "Note", "Notes", "Raises", "References", "See Also", "Todo",
    "Warning", "Warnings", "Warns", "Yields",
)  # fmt: skip
# What a section says may begin on the line of its name.
_SECTION_RE = re.compile(
    rf"^({'|'.join(map(re.escape, (*_SECTIONS, *_UNPRINTED)))}):(?:\s+(.*))?$"
)
_ARG_RE = re.compile(r"^(\*{0,2}\w+)\s*(?:\([^)]*\))?:\s*(.*)$")


@dataclass(frozen=True)
class Doc:
    """Parsed sections of a Google-style docstring."""

    summary: str = ""
    body: str = ""
    args: dict[str, str] = field(default_factory=dict)
    returns: str = ""
    example: str = ""
    #: the names of sections that are there and that help does not print
    unprinted: tuple[str, ...] = ()


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _args(lines: list[str]) -> dict[str, str]:
    """One entry per parameter; a deeper-indented line continues the entry."""
    out: dict[str, str] = {}
    lines = [line for line in lines if line.strip()]
    if not lines:
        return out
    base = min(_indent(line) for line in lines)
    name: str | None = None
    for line in lines:
        found = _ARG_RE.match(line.strip()) if _indent(line) == base else None
        if found:
            name = found.group(1).lstrip("*")
            out[name] = found.group(2).strip()
        elif name is not None:
            out[name] = f"{out[name]} {line.strip()}".strip()
    return out


def parse(text: str | None) -> Doc:
    """Parse a Google-style docstring into summary, body, args, returns and example."""
    lines = inspect.cleandoc(text or "").splitlines()
    parts: dict[str, list[str]] = {"head": []}
    current = "head"
    unprinted: list[str] = []
    for line in lines:
        found = _SECTION_RE.match(line.rstrip()) if _indent(line) == 0 else None
        if found is None:
            parts[current].append(line)
            continue
        name, rest = found.group(1), found.group(2)
        if name in _SECTIONS:
            current = _SECTIONS[name]
        elif rest and current == "head":
            # "Note: it looks only once." in the text above the sections is a
            # sentence of that text, not a section
            parts[current].append(line)
            continue
        else:
            current = f"unprinted {name}"
            unprinted.append(name)
        parts.setdefault(current, [])
        if rest:  # what a section says may begin on the line of its name
            parts[current].append(rest)
    head = "\n".join(parts["head"]).strip()
    summary, _, body = head.partition("\n\n")
    return Doc(
        summary=" ".join(summary.split()),
        body="\n".join(" ".join(p.split()) for p in body.split("\n\n")).strip(),
        args=_args(parts.get("args", [])),
        returns=" ".join(" ".join(parts.get("returns", [])).split()),
        example=inspect.cleandoc("\n".join(parts.get("example", []))).strip(),
        unprinted=tuple(dict.fromkeys(unprinted)),
    )
