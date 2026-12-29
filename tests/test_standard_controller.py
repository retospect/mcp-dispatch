"""Static and measured callers use the same snapshot with independent interpreters."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from mcp_dispatch.standard import _analysis, _controller, _stage, _static, _watch, run
from mcp_dispatch.standard._analysis import Analysis
from mcp_dispatch.standard._coverage import Coverage
from mcp_dispatch.standard._measurement import STATIC_ID, Case, Result, Run, Suite
from mcp_dispatch.standard._watch import Observed
from tests.test_standard_static import PATH, make, snapshot


def test_bad_calls_cannot_return_a_passing_report(tmp_path):
    """Caller errors raise immediately, including a measured non-repository."""
    with pytest.raises(ValueError, match="wheel"):
        run(tmp_path, measured=False, wheel=tmp_path / "a.whl")
    with pytest.raises(ValueError, match="Git"):
        run(tmp_path)
    with pytest.raises(ValueError, match="directory"):
        run(tmp_path / "missing", measured=False)


def test_static_has_no_candidate_import_and_no_write(tmp_path):
    """Even a broken package returns the same static report twice."""
    first = run(str(tmp_path), measured=False)
    assert first.breaches
    assert first == run(tmp_path, measured=False)
    assert not list(tmp_path.iterdir())
    import mcp_dispatch

    assert first.standard == "mcp-dispatch==" + mcp_dispatch.__version__


def test_missing_metadata_and_damaged_wheel_stop_before_candidate_collection(tmp_path):
    """Reject an unreadable input even if there are no scheduled results."""
    current = snapshot(**{"pyproject.toml": b"["})
    out = _controller.collect(make(current), tmp_path, None)
    assert out.evidence["incomplete"] and not out.measured.tests
    wheel = tmp_path / "broken.whl"
    wheel.write_bytes(b"corrupt")
    folder = tmp_path / "stage"
    folder.mkdir()
    with patch.object(_stage, "reserved", return_value=Result(STATIC_ID, "passed")):
        out = _controller.collect(make(snapshot()), folder, wheel)
    assert out.measured.breaches[0].check == "form.layout"


@pytest.mark.parametrize(
    "returncode,stderr", [(0, ""), (1, "AssertionError"), (1, "bad Python")]
)
def test_reserved_body_uses_the_trusted_interpreter_only(tmp_path, returncode, stderr):
    """Static rejection is a failure, a broken interpreter is an infrastructure error."""
    tree = make(snapshot()).head
    with patch.object(
        subprocess,
        "run",
        return_value=subprocess.CompletedProcess([], returncode, stderr=stderr),
    ) as invoke:
        if stderr == "bad Python":
            with pytest.raises(RuntimeError):
                _stage.reserved(tree, tmp_path)
        else:
            assert _stage.reserved(tree, tmp_path).outcome == (
                "passed" if not returncode else "failed"
            )
    command = invoke.call_args.args[0]
    assert "-I" in command
    assert "test_standard()" in command[-2]
    assert Path(command[-1]).is_relative_to(tmp_path / "static")
    assert (
        _stage.reserved(
            make(snapshot(**{"tests/test_standard.py": b"assert False"})).head, tmp_path
        ).outcome
        == "failed"
    )


def test_reconcile_measured_evidence_and_deny_shadowed_imports(tmp_path, monkeypatch):
    """The reserved result is accounted once, alongside the preselected behavior."""
    data = make(snapshot())
    item = "tests/test_first.py::test_import"
    case = Case(item, "demo", "unit")
    result = Observed(
        Run((case,), (Result(item, "passed"),), (Suite("demo", "unit", 0.1),)),
        {"demo": "elsewhere"},
        (),
        0.5,
        (),
    )
    cov = Analysis(
        {PATH: Coverage(frozenset({1, 2}), frozenset({1, 2}))}, {}, ("Bad shard",)
    )
    monkeypatch.setattr(_stage, "reserved", lambda *_: Result(STATIC_ID, "passed"))
    monkeypatch.setattr(_watch, "watch", lambda *_: result)
    monkeypatch.setattr(_analysis, "analyze", lambda *_: cov)
    (tmp_path / "site").mkdir()
    monkeypatch.setattr(
        _stage, "_tools", lambda *_: (tmp_path / "python", tmp_path / "site")
    )
    monkeypatch.setattr(_static, "compare", lambda *_: data)
    monkeypatch.setattr(_static, "ruff_sizes", lambda *_: [])
    report = run(tmp_path)
    assert {i.symbol for i in report.breaches} == {"coverage", "demo"}
    assert report.evidence["collected"] == (item, STATIC_ID)
    assert report.evidence["origins"] == result.origins
    assert len(report.tests) == 2
    assert report.units[0]["line_coverage"] == 100


def test_modified_source_blocks_measurement_and_digest_changes(tmp_path):
    """Source mode does not silently trust what tests leave in the copied package."""
    tree = make(snapshot()).head
    files = tree.snapshot.files
    bad = tmp_path / "copy"
    bad.write_text("changed", encoding="utf-8")
    stage = _stage.Stage(tmp_path, tmp_path, {PATH: bad}, {}, None, tmp_path)
    (problem,) = _stage.verify(stage, {}, tree)
    assert problem.file == PATH
    assert _stage.fingerprint(files) != _stage.fingerprint({**files, PATH: b""})
    assert _stage.fingerprint(files) == _stage.fingerprint(
        dict(reversed(list(files.items())))
    )


def test_source_stage_writes_dist_info_for_importlib_metadata(tmp_path):
    """Source mode installs editable .dist-info with extras, entry_points and metadata."""
    from importlib import metadata

    project = tmp_path / "project"
    project.mkdir()
    site = tmp_path / "site"
    site.mkdir()
    table = {
        "name": "precis-oracle",
        "version": "0.2.0",
        "description": "Oracle plugin",
        "requires-python": ">=3.12",
        "dependencies": ["pydantic>=2.7"],
        "optional-dependencies": {
            "mcp": ["mcp>=1.30,<2"],
            "meaning": ["fastembed>=0.9.1"],
            "dev": ["pytest>=9,<10; python_version >= '3.12'"],
            "direct": ['foo @ https://example.org/a;b.whl ; python_version >= "3.12"'],
        },
        "scripts": {"oracle-cli": "precis_oracle.cli:main"},
        "entry-points": {"mcp_dispatch.plugins": {"oracle": "precis_oracle:Oracle"}},
    }
    _stage._write_dist_info(table, project, site)
    (dist,) = metadata.distributions(name="precis-oracle", path=[str(site)])
    assert dist.version == "0.2.0"
    assert dist.metadata["Summary"] == "Oracle plugin"
    assert sorted(dist.metadata.get_all("Provides-Extra") or ()) == [
        "dev",
        "direct",
        "mcp",
        "meaning",
    ]
    from packaging.requirements import Requirement

    parsed = {Requirement(r).name: Requirement(r) for r in (dist.requires or ())}
    assert set(parsed) == {"pydantic", "mcp", "fastembed", "pytest", "foo"}
    assert parsed["foo"].url == "https://example.org/a;b.whl"
    assert parsed["foo"].marker is not None
    assert parsed["foo"].marker.evaluate({"extra": "direct", "python_version": "3.12"})
    assert not parsed["foo"].marker.evaluate({"extra": "mcp", "python_version": "3.12"})
    assert parsed["mcp"].marker is not None and parsed["mcp"].marker.evaluate(
        {"extra": "mcp"}
    )
    assert parsed["pytest"].marker is not None and parsed["pytest"].marker.evaluate(
        {"extra": "dev", "python_version": "3.12"}
    )
    eps = {(ep.group, ep.name): ep.value for ep in dist.entry_points}
    assert eps[("console_scripts", "oracle-cli")] == "precis_oracle.cli:main"
    assert eps[("mcp_dispatch.plugins", "oracle")] == "precis_oracle:Oracle"
