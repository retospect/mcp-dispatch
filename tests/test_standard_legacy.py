"""The temporary list can shrink without concealing new work."""

from collections.abc import Mapping

import pytest

from mcp_dispatch.standard._legacy import State, apply, parse
from mcp_dispatch.standard._records import Breach

FILE = "src/demo/a.py"
LEGACY = {"files": [FILE]}
CHECK = "size.parameters"


def issue(check=CHECK, symbol="f", file=FILE, unit="a", value=7):
    return Breach(check, unit, file, symbol, value, 5, "Fix the problem.")


def state(
    entries: Mapping[str, object] | None = LEGACY,
    lines=10,
    issues=(issue(),),
    *,
    configured=True,
):
    rules, faults = parse({} if entries is None else {"legacy": entries})
    assert not faults
    return State(rules, {FILE: lines}, issues, configured)


def checks(result):
    return sorted(b.check for b in result.breaches)


def test_same_symbol_only_and_no_growth():
    """An existing debt may shrink without hiding a new symbol in the same file."""
    assert not apply(state(lines=9), state()).breaches
    result = apply(state(issues=(issue(), issue(symbol="g"))), state())
    assert result.breaches == (issue(symbol="g"),)
    assert checks(apply(state(lines=11), state())) == ["legacy.grew"]


def test_a_growing_file_requires_full_cure_and_delisting_together():
    """Dropping the entry alone cannot make a partial repair succeed."""
    assert not apply(state(None, 11, ()), state()).breaches
    assert checks(apply(state(None, 11), state())) == [CHECK]
    assert checks(apply(state(lines=11, issues=()), state())) == [
        "legacy.grew",
        "legacy.stale",
    ]
    assert checks(
        apply(state(None, 11, ()), state(), unreadable=frozenset({FILE}))
    ) == ["legacy.grew"]


def test_entry_is_the_only_opportunity_to_add_exemptions():
    """Initial configuration may exempt a pre-existing defect, never a new one."""
    assert checks(apply(state(), state(None))) == ["legacy.added"]
    assert not apply(state(), state(None, configured=False)).breaches
    assert not apply(
        state(issues=(issue("layers.down"),)), state(None, configured=False)
    ).breaches
    assert CHECK in checks(apply(state(), state(None, issues=(), configured=False)))


@pytest.mark.parametrize(
    "check",
    [
        "doors.literal",
        "form.parse",
        "tests.failed",
        "tests.docstring",
        "tests.diff-coverage",
        "tests.slow",
    ],
)
def test_a_file_never_exempts_unrelated_checks(check):
    """Only specific file-based checks may move off the blocking list."""
    assert checks(apply(state(issues=(issue(check),)), None)) == sorted(
        [check, "legacy.stale"]
    )


def test_unit_exemptions_are_scoped_and_preserve_the_lower_value():
    """Keep the other unit's failure and never waive failed test outcomes."""
    entries = {"units": {"a": ["tests.floor", "tests.total-time"]}}
    fails = (
        issue("tests.floor", "lines", "", value=75),
        issue("tests.floor", "branches", "", value=61),
        issue("tests.floor", "lines", "", "b", 40),
        issue("tests.failed", "", ""),
        issue("tests.total-time", "", "", value=600),
    )
    result = apply(state(entries, issues=fails), None, measured=True)
    assert result.breaches == fails[2:4]
    assert result.skipped == {("tests.floor", "a"): 61, ("tests.total-time", "a"): 600}
    assert not apply(state(entries, issues=()), None).breaches
    assert (
        checks(apply(state(entries, issues=()), None, measured=True))
        == ["legacy.stale"] * 2
    )


def test_new_unit_exemptions_are_rejected_even_in_static_mode():
    """A unit split cannot create another allowance."""
    entries = {"units": {"b": ["size.unit"]}}
    assert checks(apply(state(entries, issues=()), state(None))) == [
        "legacy.added",
        "legacy.stale",
    ]


@pytest.mark.parametrize(
    "data",
    [
        [],
        {"files": "x"},
        {"files": ["../x"]},
        {"files": [FILE, FILE]},
        {"units": {"a": ["tests.failed"]}},
        {"units": []},
        {"all": True},
    ],
)
def test_bad_keys_selectors_and_checks_block_the_run(data):
    """Bad entries yield configuration errors even if checks have no findings."""
    _, faults = parse({"legacy": data})
    assert faults and all(b.check == "form.parse" for b in faults)
