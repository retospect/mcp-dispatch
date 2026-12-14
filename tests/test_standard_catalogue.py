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
