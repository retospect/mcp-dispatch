"""What several test files need: skill files written into a directory, a
plugin given a skills directory, and the reference plugin of the trials."""

from __future__ import annotations

import importlib.util
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import Plugin

TRIALS = Path(__file__).parent.parent / "trials" / "guide"
#: a plugin that passes the check, with one skill and its index
REFERENCE = TRIALS / "reference"


def skill_text(
    title: str = "Lend a book",
    summary: str = "record who borrowed a book and get it back",
    answers: Sequence[str] = ("how do I lend a book to someone?",),
    body: str = "Ask who wants it, then lend it.",
) -> str:
    lines = ["---", f"title: {title}", f"summary: {summary}", "answers:"]
    lines += [f"  - {answer}" for answer in answers]
    return "\n".join([*lines, "---", "", body, ""])


def write_skill(directory: Path, name: str, **parts: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    file = directory / f"{name}.md"
    file.write_text(skill_text(**parts), encoding="utf-8")
    return file


def shipping(plugin: type[Plugin], directory: Path) -> type[Plugin]:
    """The plugin class with ``directory`` as its skills directory."""
    found: type[Plugin] = type(
        plugin.__name__,
        (plugin,),
        {"__doc__": plugin.__doc__, "skills_dir": classmethod(lambda cls: directory)},
    )
    return found


def load(name: str, file: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A module from a file, known to Python as ``name`` for this test."""
    spec = importlib.util.spec_from_file_location(name, file)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, module)
    spec.loader.exec_module(module)
    return module


def copy_reference(directory: Path) -> Path:
    """A copy of the reference plugin's directory: ``stock.py`` and its
    ``skills/``."""
    return shutil.copytree(
        REFERENCE,
        directory,
        ignore=shutil.ignore_patterns("__pycache__"),
        dirs_exist_ok=True,
    )


class Point:
    """An entry point, as far as the registry looks at one: what it loads is a
    plugin class, or the error that loading it raises."""

    def __init__(self, name: str, loaded: Any, value: str | None = None) -> None:
        self.name, self.loaded = name, loaded
        #: as the entry point is written: two plugins never have the same
        self.value = value or f"{name}:Plugin"
        self.loads = 0  # how often its class was asked for

    def load(self) -> Any:
        self.loads += 1
        if isinstance(self.loaded, Exception):
            raise self.loaded
        return self.loaded
