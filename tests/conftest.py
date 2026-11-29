from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import Plugin
from mcp_dispatch import registry as registry_module
from tests.helpers import TRIALS, copy_reference, load


@pytest.fixture(autouse=True)
def skills_from_the_index(monkeypatch: pytest.MonkeyPatch) -> None:
    """The command line switches the process to reading skill files; every
    test starts as a running host does, and leaves it so."""
    monkeypatch.setattr(registry_module, "default_skills_from", "index")


@pytest.fixture
def stock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> type[Plugin]:
    """The reference plugin, from a copy a test may change: its skills are in
    ``tmp_path / "reference" / "skills"``."""
    directory = copy_reference(tmp_path / "reference")
    found: type[Plugin] = load(
        "reference_stock", directory / "stock.py", monkeypatch
    ).Stock
    return found


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """What the reference plugin's actions get as ``call``: the store of the
    host it was written for, loaded from a copy like the plugin."""
    source = TRIALS / "template" / "src" / "labkit" / "store.py"
    copy = Path(shutil.copy(source, tmp_path / "labkit_store.py"))
    return load("labkit_store", copy, monkeypatch).Store(tmp_path / "labkit.json")


@pytest.fixture(autouse=True)
def only_model_tests_can_load_the_real_model(request, monkeypatch):
    from mcp_dispatch import _skill_meaning

    if request.node.get_closest_marker("real_model"):
        return

    def unexpected_load():
        pytest.fail("this test tried to load the real skill search model")

    monkeypatch.setattr(_skill_meaning, "_runtime", _skill_meaning._Runtime())
    monkeypatch.setattr(_skill_meaning, "_load", unexpected_load)
