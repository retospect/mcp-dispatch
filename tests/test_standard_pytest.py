"""One isolated candidate process reports its inventory before running tests."""

import json
import os
import subprocess
import sys
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest
from coverage import CoverageData

from mcp_dispatch.standard import _pytest as runner

type Event = dict[str, Any]


def project(tmp_path: Path) -> Path:
    root = tmp_path / "snapshot"
    package = root / "src/example"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(
        "def f(x):\n    if x:\n        return 1\n    return 0\n", encoding="utf-8"
    )
    (package / "unused.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests/test_standard.py").write_text(
        "raise RuntimeError('reserved')\n", encoding="utf-8"
    )
    (root / "pyproject.toml").write_text(
        """[tool.pytest.ini_options]
addopts = "-x -k not_selected_by_default"
markers = ["contract: external"]
[tool.coverage.run]
omit = ["*example*"]
""",
        encoding="utf-8",
    )
    return root


def launch(
    root: Path,
    owners: dict[str, str | None],
    expected: int,
    **options: object,
) -> list[Event]:
    folder = root.parent
    events = folder / "observations.jsonl"
    job = folder / "job.json"
    job.write_text(
        json.dumps(
            {
                "events": str(events),
                "coverage": str(folder / "coverage.data"),
                "sources": [str(root / "src/example")],
                "paths": [str(root / "src"), str(root)],
                "owners": {"tests/" + key: value for key, value in owners.items()},
                **options,
            }
        ),
        encoding="utf-8",
    )
    process = subprocess.run(
        [sys.executable, "-I", runner.__file__, str(job)],
        cwd=root,
        env={
            **os.environ,
            "PYTEST_ADDOPTS": "-k no_test_selected",
            "PYTEST_PLUGINS": "not_installed",
        },
        capture_output=True,
        encoding="utf-8",
        timeout=20,
    )
    assert process.returncode == expected, process.stdout + process.stderr
    rows = [
        json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()
    ]
    assert rows[-1]["event"] == "finish" and rows[-1]["exit"] == expected
    return rows


@pytest.mark.contract
def test_the_complete_inventory_precedes_execution_by_owner_and_suite(
    tmp_path: Path,
) -> None:
    """A failing contract and addopts cannot suppress the following units."""
    root = project(tmp_path)
    for path in ("a", "z"):
        (root / f"tests/test_{path}.py").write_text(
            """import pytest
from example import f
@pytest.mark.contract
def test_external():
    assert f(True) == 0
def test_pure():
    assert f(False) == 0
""",
            encoding="utf-8",
        )
    (root / "tests/test_joint.py").write_text(
        "def test_both(): pass\n", encoding="utf-8"
    )
    owners = {"test_a.py": "z", "test_z.py": "a", "test_joint.py": None}
    rows = launch(root, owners, 1)
    assert rows[0]["event"] == "inventory"
    assert len(rows[0]["cases"]) == 5
    assert [(r["unit"], r["suite"]) for r in rows if r["event"] == "start"] == [
        ("a", "unit"),
        ("a", "contract"),
        ("z", "unit"),
        ("z", "contract"),
        (None, "integration"),
    ]
    assert [r["event"] for r in rows] == ["inventory"] + [
        "start",
        "result",
        "end",
    ] * 5 + ["finish"]
    assert [r["outcome"] for r in rows if r["event"] == "result"] == [
        "passed",
        "failed",
    ] * 2 + ["passed"]
    assert all(r["seconds"] > 0 for r in rows if r["event"] == "end")
    package = root / "src/example"
    source = str(package / "__init__.py")
    assert rows[-1]["origins"] == {"example": source}
    data = CoverageData(basename=str(tmp_path / "coverage.data"))
    data.read()
    assert data.has_arcs() and set(data.measured_files()) == {
        source,
        str(package / "unused.py"),
    }
    assert set(data.contexts_by_lineno(source)[3]) == {
        "tests/test_a.py::test_external",
        "tests/test_z.py::test_external",
    }
    assert set(data.contexts_by_lineno(source)[4]) == {
        "tests/test_a.py::test_pure",
        "tests/test_z.py::test_pure",
    }


@pytest.mark.contract
def test_final_outcomes_include_fixture_failures_and_expected_failures(
    tmp_path: Path,
) -> None:
    """A passing call followed by failing teardown cannot produce a pass."""
    root = project(tmp_path)
    (root / "tests/test_suite.py").write_text(
        """import pytest
@pytest.fixture
def setup():
    raise RuntimeError()
@pytest.fixture
def teardown():
    yield
    raise RuntimeError()
def test_setup(setup): pass
def test_teardown(teardown): pass
def test_skip(): pytest.skip("missing service")
@pytest.mark.xfail(reason="known")
def test_xfail(): assert False
@pytest.mark.xfail(reason="was broken", strict=False)
def test_xpass(): pass
def test_last(): pass
""",
        encoding="utf-8",
    )
    rows = launch(root, {"test_suite.py": "alpha"}, 1)
    results = [r for r in rows if r["event"] == "result"]
    assert [r["outcome"] for r in results] == [
        "error",
        "error",
        "skipped",
        "xfailed",
        "xpassed",
        "passed",
    ]
    assert all(r["setup"] > 0 and r["teardown"] > 0 for r in results)
    assert results[0]["call"] == 0
    assert results[-1]["call"] > 0
    assert results[1]["reason"] == "teardown failed"
    assert "missing service" in results[2]["reason"]


@pytest.mark.contract
def test_removed_items_are_detected_and_collection_errors_do_not_end_the_run(
    tmp_path: Path,
) -> None:
    """A test hook may remove an item without reporting its deselection."""
    root = project(tmp_path)
    (root / "tests/conftest.py").write_text(
        "def pytest_collection_modifyitems(items):\n    items[:] = [i for i in items if i.name != 'test_lost']\n",
        encoding="utf-8",
    )
    (root / "tests/test_broken.py").write_text("1/0\n", encoding="utf-8")
    (root / "tests/test_extra.py").write_text(
        "def test_unowned(): pass\n", encoding="utf-8"
    )
    (root / "tests/test_main.py").write_text(
        """import pytest
def test_lost(): assert False
@pytest.mark.contract("bad")
def test_last(): pass
""",
        encoding="utf-8",
    )
    rows = launch(root, {"test_broken.py": "a", "test_main.py": "a"}, 1)
    assert {r["file"] for r in rows if r["event"] == "collection_error"} == {
        "tests/test_broken.py",
        "tests/test_extra.py",
        "tests/test_main.py",
    }
    (inventory,) = [r for r in rows if r["event"] == "inventory"]
    assert [c["id"] for c in inventory["cases"]] == [
        "tests/test_main.py::test_lost",
        "tests/test_main.py::test_last",
    ]
    assert [r["outcome"] for r in rows if r["event"] == "result"] == [
        "deselected",
        "passed",
    ]


@pytest.mark.contract
def test_a_recovery_run_omits_prior_units_without_erasing_their_inventory(
    tmp_path: Path,
) -> None:
    """The controller can compare inventories before accepting a resumed suite."""
    root = project(tmp_path)
    (root / "tests/test_done.py").write_text(
        "def test_done(): assert False\n", encoding="utf-8"
    )
    (root / "tests/test_next.py").write_text(
        "def test_next(): pass\n", encoding="utf-8"
    )
    rows = launch(
        root, {"test_done.py": "done", "test_next.py": "next"}, 0, exclude=["done"]
    )
    assert len(rows[0]["cases"]) == 2
    assert [r["id"] for r in rows if r["event"] == "result"] == [
        "tests/test_next.py::test_next"
    ]
    data = CoverageData(basename=str(tmp_path / "coverage.data"))
    data.read()
    assert data.has_arcs()
    assert set(data.measured_files()) == {
        str(p) for p in (root / "src/example").glob("*.py")
    }
    assert all(not data.lines(p) for p in data.measured_files())


@pytest.mark.contract
def test_no_behavioral_tests_still_gives_an_empty_inventory(tmp_path: Path) -> None:
    """The reserved static file never imports into this process."""
    rows = launch(project(tmp_path), {}, 5)
    assert rows == [
        {"event": "inventory", "cases": []},
        {"event": "finish", "exit": 5, "origins": {}},
    ]


def phase(name: str, outcome: str = "passed") -> Any:
    return Mock(
        when=name,
        failed=outcome == "failed",
        skipped=outcome == "skipped",
        duration=0.1,
        nodeid="test_x",
        spec=[],
    )


def test_one_final_result_needs_a_complete_set_of_phase_reports() -> None:
    """A missing call requires an actual setup skip or error."""
    setup, call, teardown = (phase(name) for name in ("setup", "call", "teardown"))
    assert runner._status([setup, call, teardown, teardown])[0] == "error"
    assert runner._status([setup, teardown])[0] == "error"
    assert runner._status([setup, call, teardown]) == ("passed", None)
    skip = phase("setup", "skipped")
    skip.longrepr = ("file", 1, "setup dependency")
    assert runner._status([skip, teardown]) == ("skipped", "setup dependency")
    skip.wasxfail = "known failure"
    assert runner._status([skip, teardown]) == ("xfailed", "known failure")
    call.wasxfail = "formerly failing"
    assert runner._status([setup, call, teardown]) == ("xpassed", "formerly failing")
    failed = phase("call", "failed")
    assert runner._status([setup, failed, teardown])[0] == "failed"
    broken = phase("teardown", "failed")
    assert runner._status([setup, failed, broken]) == ("error", "teardown failed")


def test_the_observer_flushes_an_active_suite_before_the_first_test_finishes() -> None:
    """A controller must see the start, even if the first test hangs."""
    stream = StringIO()
    coverage = Mock()
    observer = runner.Observer(
        stream, coverage, {"tests/test_x.py": "unit-a"}, frozenset()
    )
    item = Mock(nodeid="test_x", path=Path.cwd() / "tests/test_x.py")
    item.iter_markers.return_value = []
    observer.pytest_itemcollected(item)
    session = Mock(items=[item])
    observer.pytest_collection_finish(session)
    protocol = observer.pytest_runtest_protocol(item, None)
    next(protocol)
    assert [json.loads(row)["event"] for row in stream.getvalue().splitlines()] == [
        "inventory",
        "start",
    ]
    coverage.switch_context.assert_called_once_with("test_x")
    for name in ("setup", "call", "teardown"):
        observer.pytest_runtest_logreport(phase(name))
    with pytest.raises(StopIteration):
        next(protocol)
    rows = [json.loads(row) for row in stream.getvalue().splitlines()]
    assert rows[-2]["outcome"] == "passed"
    assert rows[-1]["event"] == "end"
    coverage.save.assert_called_once()
    with pytest.raises(ValueError, match="Unexpected test report"):
        observer.pytest_runtest_logreport(phase("setup"))


def test_a_malformed_marker_and_silent_removal_do_not_hide_an_item() -> None:
    """Collection errors and the original inventory survive selection."""
    stream = StringIO()
    observer = runner.Observer(stream, Mock(), {"test_x.py": None}, frozenset())
    item = Mock(nodeid="test_x", path=Path.cwd() / "test_x.py")
    item.iter_markers.return_value = [Mock(args=("argument",))]
    observer.pytest_itemcollected(item)
    observer.pytest_itemcollected(Mock(path=Path.cwd() / "test_other.py"))
    observer.pytest_collectreport(
        Mock(passed=False, nodeid="test_broken.py", outcome="failed")
    )
    observer.pytest_collection_finish(Mock(items=[]))
    rows = [json.loads(row) for row in stream.getvalue().splitlines()]
    assert [r["event"] for r in rows] == ["collection_error"] * 3 + [
        "inventory",
        "result",
    ]
    assert rows[3]["cases"] == [{"id": "test_x", "unit": None, "suite": "integration"}]
    assert rows[4]["outcome"] == "deselected"
    assert observer.pytest_ignore_collect(Path.cwd() / "tests/test_standard.py")
    assert observer.pytest_ignore_collect(item.path) is None


def test_configuration_ignores_ambient_filters_and_rejects_reused_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The staged checkout never receives runner observations."""
    root = project(tmp_path)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(
        os, "environ", {"COVERAGE_FILE": "bad", "PYTEST_ADDOPTS": "-x", "LANG": "C"}
    )
    file = tmp_path / "events"
    job = {
        "events": str(file),
        "coverage": str(tmp_path / "data"),
        "paths": [str(root)],
        "sources": [str(root / "src/example")],
        "owners": {},
    }
    with pytest.raises(ValueError, match="distinct"):
        runner.main({**job, "coverage": str(file)})
    with pytest.raises(ValueError, match="outside"):
        runner.main({**job, "events": str(root / "bad")})
    with (
        patch.object(runner, "Coverage") as coverage,
        patch.object(pytest, "main", return_value=0) as execute,
    ):
        assert runner.main(job) == 0
    assert os.environ == {"LANG": "C", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}
    assert "addopts=" in execute.call_args.args[0]
    assert (
        coverage.call_args.kwargs["branch"]
        and not coverage.call_args.kwargs["config_file"]
    )
    assert coverage.return_value.stop.called
    assert coverage.return_value.save.called
    assert json.loads(file.read_text(encoding="utf-8"))["event"] == "finish"
    with pytest.raises(ValueError, match="fresh"):
        runner.main(job)


def test_observer_resolves_before_the_checkout_is_visible(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project with a lookalike package cannot replace the workflow observer."""
    root = project(tmp_path)
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "path", sys.path.copy())
    monkeypatch.setattr(os, "environ", {})
    observer = object()

    def resolve(name: str) -> object:
        assert name == "mcp_dispatch._workflows"
        assert str(root) not in sys.path
        return observer

    job = {
        "events": str(tmp_path / "events"),
        "coverage": str(tmp_path / "data"),
        "paths": [str(root)],
        "sources": [str(root / "src/example")],
        "owners": {},
        "observations": "{}",
    }
    with (
        patch.object(runner, "Coverage"),
        patch.object(runner, "importlib", import_module=resolve),
        patch.object(pytest, "main", return_value=0) as execute,
    ):
        assert runner.main(job) == 0
    assert str(root) == sys.path[0]
    assert execute.call_args.kwargs["plugins"][-1] is observer
