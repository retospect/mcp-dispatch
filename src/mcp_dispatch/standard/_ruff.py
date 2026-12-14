"""Measure complexity and argument counts on the exact text that was parsed."""

import ast
import json
import re
import subprocess
import sysconfig
from pathlib import Path

from ._records import Breach
from ._rules import LIMITS
from ._source import Source, definitions

_RUFF = Path(sysconfig.get_path("scripts")) / "ruff"
_RULES = {
    "C901": (
        "size.complexity",
        "lint.mccabe.max-complexity",
        LIMITS["size.complexity"],
    ),
    "PLR0913": ("size.parameters", "lint.pylint.max-args", LIMITS["size.parameters"]),
}


def _measurements(text: str) -> list[tuple[str, int, int]]:
    command = [
        str(_RUFF),
        "check",
        "--isolated",
        "--no-cache",
        "--ignore-noqa",
        "--select",
        ",".join(_RULES),
        "--output-format",
        "json",
        "--stdin-filename",
        "input.py",
    ]
    for _, setting, limit in _RULES.values():
        command.extend(["--config", f"{setting}={limit}"])
    result = subprocess.run(
        [*command, "-"], input=text, capture_output=True, encoding="utf-8", env={}
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(f"Ruff failed ({result.returncode}): {result.stderr}")
    rows = json.loads(result.stdout)
    if not isinstance(rows, list) or bool(rows) != bool(result.returncode):
        raise RuntimeError("Ruff's exit status and diagnostics disagree")
    measurements = []
    for row in rows:
        code = row["code"]
        numbers = re.search(r"\((\d+) > (\d+)\)$", row["message"])
        if code not in _RULES or not numbers or int(numbers[2]) != _RULES[code][2]:
            raise RuntimeError(f"Unexpected Ruff diagnostic: {row['message']}")
        measurements.append((code, row["location"]["row"], int(numbers[1])))
    return measurements


def ruff_sizes(source: Source) -> list[Breach]:
    """Resolve Ruff's location to the same qualified name as the AST checks."""
    symbols = {
        row: name
        for name, node in definitions(source.tree)
        if not isinstance(node, ast.ClassDef)
        for row in range(node.lineno, node.body[0].lineno + 1)
    }
    breaches = []
    for code, line, measured in _measurements(source.text):
        check, _, limit = _RULES[code]
        symbol = symbols[line]
        metric = "complexity" if code == "C901" else "parameter count"
        text = f"{source.file}:{line} Reduce {symbol}'s {metric} from {measured} to {limit} or less."
        breaches.append(
            Breach(check, source.unit, source.file, symbol, measured, limit, text)
        )
    return breaches
