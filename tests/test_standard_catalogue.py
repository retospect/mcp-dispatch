"""Canonical rule readings belong to their wheel, independently of source layout."""

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest

from mcp_dispatch.standard import _catalogue as catalogue
from mcp_dispatch.standard import _stage
from tests.test_standard_static import make, snapshot


@pytest.fixture
def files():
    base = Path(__file__).parent.parent
    return {
        p.relative_to(base).as_posix(): p.read_bytes()
        for p in (base / "src/mcp_dispatch/standard").glob("*.py")
    }


def readings(files, version="1.0.0"):
    data = json.loads(catalogue.build(files, version))
    return {r["id"]: r for r in data["records"]}


def test_canonical_unicode_and_thresholds_have_one_exact_reading(files):
    """Object order, UTF-8 and numeric limits determine the revision."""
    assert catalogue.canonical({"z": True, "a": "é"}) == b'{"a":"\xc3\xa9","z":true}'
    with pytest.raises(ValueError):
        catalogue.canonical({"invalid": float("nan")})
    entries = readings(files)
    assert list(entries) == sorted(entries)
    assert entries["slice.full"]["values"] == {
        "source_lines": 500,
        "test_lines": 1500,
        "source_median": 300,
    }
    assert entries["slice.short"]["values"] == {"source_lines": 50, "test_lines": 150}
    for record in entries.values():
        revision = record.pop("revision")
        assert hashlib.sha256(catalogue.canonical(record)).hexdigest() == revision


def test_a_threshold_change_revises_exactly_one_rule(files):
    """Formatting and release labels are inert, a different enforced value is functional."""
    original = readings(files)
    files[catalogue.SOURCE] = b"\n\n" + files[catalogue.SOURCE]
    assert readings(files, "1.0.1") == original
    files[catalogue.SOURCE] = files[catalogue.SOURCE].replace(
        b'"size.file": 400', b'"size.file": 401'
    )
    updated = readings(files)
    assert [k for k in original if updated[k] != original[k]] == ["size.file"]
    assert updated["size.file"]["values"] == {"limit": 401}
    assert "401" in updated["size.file"]["requirement"]


def test_a_retirement_is_visible_and_reserves_the_id(files):
    """The same identity cannot be retired and live or point at a missing rule."""
    text = files[catalogue.SOURCE]

    def retired(old, new):
        files[catalogue.SOURCE] = text.replace(
            b" = {}", f' = {{"{old}":["{new}"]}}'.encode()
        )
        return readings(files)

    assert retired("size.old", "size.file")["size.old"]["retired"]
    with pytest.raises(ValueError, match="retired"):
        retired("size.file", "size.function")
    with pytest.raises(ValueError, match="successor"):
        retired("size.old", "size.gone")


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b'"size.file": 400', b'"size.file": 0'),
        (b'"size.file": 400', b'**{"size.file": 400}'),
        (b'"size.file": 400', b'"unused.id": 1, "size.file":400'),
        (b'"size.forwarder"', b'"size.inheritance"'),
        (b'"size.forwarder"', b'"size.unchecked"'),
        (b'"File length"', b'""'),
        (b"LIMITS =", b"OTHER ="),
    ],
)
def test_bad_declarations_cannot_produce_a_catalogue(files, old, new):
    """Reject duplicate, missing and malformed rule declarations."""
    files[catalogue.SOURCE] = files[catalogue.SOURCE].replace(old, new)
    with pytest.raises((KeyError, ValueError)):
        readings(files)


@pytest.mark.parametrize("extra", [b"LIMITS = {}", b"raise AssertionError()"])
def test_candidate_declarations_are_never_executed(files, extra):
    """Even in a build comparison only trusted code can evaluate the data."""
    files[catalogue.SOURCE] += extra
    with pytest.raises(ValueError):
        readings(files)


def test_source_staging_provides_the_same_resource_as_the_wheel(files, tmp_path):
    """Build the resource in a disposable copy and leave the checkout alone."""
    tree = make(snapshot()).head
    tree = replace(
        tree,
        form=replace(tree.form, project={"name": "mcp-dispatch", "version": "1.0.0"}),
        snapshot=replace(tree.snapshot, files=files),
    )
    _stage._copy(tree, tmp_path)
    assert (tmp_path / "src" / catalogue.RESOURCE).read_bytes() == catalogue.build(
        files, "1.0.0"
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b'"size.file": 400', b'"size.file": 399, "size.file": 400'),
        (b'"source_lines": 50,', b'"source_lines": 49, "source_lines": 50,'),
        (b" = {}", b' = {"size.old": ["size.file"], "size.old": []}'),
    ],
)
def test_duplicate_keys_cannot_replace_a_prior_reading(files, old, new):
    """Reject duplicate limits, nested planning fields and retirement identities."""
    files[catalogue.SOURCE] = files[catalogue.SOURCE].replace(old, new)
    with pytest.raises(ValueError, match="Duplicate"):
        readings(files)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (b'"size.forwarder"', b'"form.name"'),
        (b'"size.forwarder"', b'"legacy.files"'),
        (b'"slice.short"', b'"slice.local"'),
        (b'"source_lines": 50,', b'"unused": 80, "source_lines": 50,'),
        (b'"source_median": 300,', b""),
    ],
)
def test_only_emitted_checks_and_the_two_planning_schemas_are_accepted(files, old, new):
    """A stray literal, unrelated suffix or invented plan cannot register a rule."""
    files[catalogue.SOURCE] = files[catalogue.SOURCE].replace(old, new)
    with pytest.raises(ValueError):
        readings(files)


@pytest.mark.parametrize(
    ("module", "old", "new"),
    [
        ("_size", b"from ._rules import LIMITS", b"from ._other import LIMITS"),
        ("_size", b"_UNIT = LIMITS", b"_FILE = 400\n_UNIT = LIMITS"),
        ("_ruff", b"Breach(check,", b"print(check,"),
        ("_ruff", b'"lint.pylint.max-args", ', b""),
        ("_coverage", b"Breach(check,", b"print(check,"),
        ("_coverage", b"value, minimum, text)", b"value, 85, text)"),
        ("_size", b'excess("size.function",', b'print("size.function",'),
        ("_size", b'_FUNCTION = LIMITS["size.function"]', b"_FUNCTION = 40"),
        ("_size", b"counts[-1], _FILE)", b"counts[-1], _UNIT)"),
        ("_measurement", b'_STOP, "tests.failed"', b'_UNIT, "tests.failed"'),
        ("_measurement", b'_TOTAL, "tests.total-time"', b'300, "tests.total-time"'),
        ("_coverage", b'"lines", _DIFF)', b'"lines", _FLOOR)'),
        ("_ruff", b'LIMITS["size.complexity"]', b'LIMITS["size.parameters"]'),
        (
            "_inheritance",
            b"depth,\n                _LIMIT,",
            b"depth,\n                2,",
        ),
        ("_version", b'issue("upgrading",', b'print("upgrading",'),
        ("_legacy", b'_problem("added",', b'print("added",'),
    ],
)
def test_enforcement_must_use_the_corresponding_limit(files, module, old, new):
    """A skip list, limit lookup or unrelated diagnostic cannot stand in for a check."""
    path = f"src/mcp_dispatch/standard/{module}.py"
    assert old in files[path]
    files[path] = files[path].replace(old, new)
    with pytest.raises(ValueError):
        readings(files)


def test_an_emitted_check_cannot_be_omitted_from_the_catalogue(files):
    """Every active check, including one without a threshold, needs a record."""
    text = files[catalogue.SOURCE]
    begin = text.index(b'    (\n        "doors.typed",')
    end = text.index(b'    (\n        "layers.listed",')
    files[catalogue.SOURCE] = text[:begin] + text[end:]
    with pytest.raises(ValueError, match=r"doors\.typed"):
        readings(files)


def test_only_the_build_inputs_can_register_enforcement(files):
    """The checker's larger snapshot must agree with the hook's module inventory."""
    original = readings(files)
    diagnostic = b'Breach("size.fixture", None, "", "", None, None, "test")'
    files["tests/test_fixture.py"] = diagnostic
    files["src/mcp_dispatch/standard/fixtures/ignored.py"] = diagnostic
    assert readings(files) == original
