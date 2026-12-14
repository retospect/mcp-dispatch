"""Source templates for a typed Python distribution."""

import ast
import keyword
import re
import tomllib
from difflib import unified_diff

PROJECT = "pyproject.toml"
_PIN = "mcp-dispatch[dev]>=1,<2"
_STATIC = r'''from pathlib import Path
from mcp_dispatch.standard import run

def test_standard() -> None:
    """The package passes the static checks of the standard."""
    report = run(Path(__file__).parent.parent, measured=False)
    assert not report.breaches, "\n".join(b.text for b in report.breaches)
'''
_WORKFLOW = """name: Check package
on: [push, pull_request]
permissions:
  contents: read
jobs:
  package:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: astral-sh/setup-uv@v6
      - run: uv sync --locked
      - run: uv run --locked mcp-dispatch check package
"""
_IGNORE = """/.venv/
/build/
/dist/
__pycache__/
.pytest_cache/
"""


def package(name: str) -> str:
    """Map a distribution basename to one valid Python import."""
    if not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?", name):
        raise ValueError("Use a distribution name without a path, e.g. stock-room.")
    module = re.sub(r"[-_.]+", "_", name.lower())
    if module[0].isdigit() or keyword.iskeyword(module):
        module = "_" + module
    return module


def _manifest(name: str, module: str) -> str:
    return f'''[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "{name}"
version = "0.1.0"
description = "Python library for {name}"
requires-python = ">=3.12"
readme = "README.md"
license = {{ file = "LICENSE" }}
license-files = ["LICENSE"]
dependencies = []

[dependency-groups]
dev = ["{_PIN}"]

[tool.hatch.build.targets.wheel]
packages = ["src/{module}"]

[tool.pytest.ini_options]
markers = ["contract: uses a real service, process or network"]

[tool.mcp-dispatch.standard]
layers = []

[tool.mcp-dispatch.standard.units.{module}]
sources = ["src/{module}"]
tests = ["tests"]
exports = ["{module}"]
requires = []
'''


def _instructions(name: str) -> str:
    return f"""# Working on {name}

- Start with `uv run mcp-dispatch guide package`.
- Expose an action with `uv run mcp-dispatch guide plugin`.
- Mount plugins with `uv run mcp-dispatch guide host`.
- Plan changes with `uv run mcp-dispatch guide spec`.
- Prepare evidence with `uv run mcp-dispatch guide testing`.
- Run `uv run mcp-dispatch check package` before submitting changes.
- Read `uv run mcp-dispatch check release --help` for the release inputs.

Keep generated catalogues, inventories and reports out of Git.

## Local guidance
"""


def templates(name: str) -> dict[str, str]:
    module = package(name)
    return {
        PROJECT: _manifest(name, module),
        "AGENTS.md": _instructions(name),
        "README.md": f"# {name}\n\nSee AGENTS.md for setup and testing.\n",
        "CHANGELOG.md": "## 0.1.0\n\nInitial package.\n",
        ".gitignore": _IGNORE,
        ".github/workflows/check.yml": _WORKFLOW,
        f"src/{module}/__init__.py": f'"""{name} package."""\n\n__all__ = []\n',
        f"src/{module}/py.typed": "",
        "tests/test_standard.py": _STATIC,
        "tests/unit/test_exports.py": f'''import {module} as package


def test_public_names_resolve() -> None:
    """Each declared export is available on the installed package."""
    for name in package.__all__:
        assert hasattr(package, name), name
''',
        "tests/contract/test_import.py": f'''import subprocess
import sys

import pytest


@pytest.mark.contract
def test_package_imports_in_an_isolated_process() -> None:
    """A fresh interpreter imports the installed package without a checkout path."""
    subprocess.run([sys.executable, "-I", "-c", "import {module}"], check=True)
''',
    }


def name_from(text: str, default: str) -> str:
    try:
        value = tomllib.loads(text).get("project", {})
    except tomllib.TOMLDecodeError:
        package(default)
        return default
    name = value.get("name", default) if isinstance(value, dict) else default
    if not isinstance(name, str):
        raise ValueError("Specify a distribution name under [project].")
    package(name)
    return name


def _metadata(text: str) -> bool:
    data = tomllib.loads(text)
    project = data["project"]
    required = (
        "name",
        "version",
        "description",
        "readme",
        "requires-python",
        "license",
        "license-files",
    )
    settings = data["tool"]
    standard = settings["mcp-dispatch"]["standard"]
    markers = settings["pytest"]["ini_options"]["markers"]
    return bool(
        all(project.get(k) for k in required)
        and _PIN in data["dependency-groups"]["dev"]
        and isinstance(standard["layers"], list)
        and standard.get("units")
        and any(s.partition(":")[0].strip() == "contract" for s in markers)
    )


def _suggest(path: str, current: str, expected: str) -> str:
    if path == PROJECT and _metadata(current):
        return current
    if path == "AGENTS.md":
        missing = [
            line for line in expected.splitlines() if line and line not in current
        ]
        if missing:
            return current.rstrip("\n") + "\n\n" + "\n".join(missing) + "\n"
        return current
    if path == ".gitignore":
        missing = [
            line for line in expected.splitlines() if line not in current.splitlines()
        ]
        return (
            current.rstrip("\n") + "\n" + "".join(line + "\n" for line in missing)
            if missing
            else current
        )
    if path == "tests/test_standard.py" and ast.dump(ast.parse(current)) == ast.dump(
        ast.parse(expected)
    ):
        return current
    if path in ("README.md", "CHANGELOG.md") or path.startswith("src/"):
        return current
    return expected


def patch(path: str, current: str, expected: str) -> str:
    """Offer a reference diff for manual reconciliation, never an in-place edit."""
    if current == expected:
        return ""
    try:
        proposal = _suggest(path, current, expected)
    except (ValueError, KeyError, TypeError, AttributeError, SyntaxError):
        proposal = expected
    return "\n".join(
        unified_diff(
            current.splitlines(),
            proposal.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
        )
    )
