"""One report must keep development changes separate from release history."""

from dataclasses import replace

import pytest

from mcp_dispatch.standard import _inputs, _static
from mcp_dispatch.standard._diff import compare
from mcp_dispatch.standard._form import STATIC_TEST
from mcp_dispatch.standard._inputs import Snapshot
from mcp_dispatch.standard._tree import read

PATH = "src/demo/__init__.py"
INTRO = b'__all__ = ["current"]\ncurrent = 1\n'
MANIFEST = b"""[project]
name="demo"
version="1.0.0"
description="Example"
readme="README.md"
license="MIT"
license-files=["LICENSE"]
requires-python=">=3.12"
[dependency-groups]
dev=["mcp-dispatch[dev]>=1,<2"]
[tool.pytest.ini_options]
markers=["contract: external"]
[tool.mcp-dispatch.standard]
layers=[]
"""


def snapshot(**changes):
    files = {
        PATH: INTRO,
        "src/demo/py.typed": b"",
        "README.md": b"Demo",
        "LICENSE": b"MIT",
        "AGENTS.md": b"",
        "tests/test_standard.py": STATIC_TEST.encode(),
        "CHANGELOG.md": b"## 1.0.0\n",
        "pyproject.toml": MANIFEST,
        "uv.lock": b'[[package]]\nname="demo"\nversion="1.0.0"\n[[package]]\nname="mcp-dispatch"\nversion="1.2.0"\n',
    }
    files.update(changes)
    return Snapshot(files, frozenset(files), "abc", ())


def make(head, base=None, release=None):
    current = read(head)
    old = read(base) if base else None
    diff = (
        compare(base, head, sources=frozenset({PATH}), shipped=_static.shipped(current))
        if base
        else None
    )
    prior = ("1.0.0", read(release)) if release else None
    return _static.Comparison(current, old, diff, prior)


@pytest.fixture(autouse=True)
def no_process(monkeypatch):
    monkeypatch.setattr(_static, "ruff_sizes", lambda source: [])


def test_one_complete_static_result_is_repeatable_and_nested_fields_are_read_only():
    """The same exact inputs require no measurement or new release."""
    before = snapshot()
    data = make(before, before, before)
    report = _static.report(data, "dev")
    assert report == _static.report(data, "dev")
    assert not report.breaches
    assert report.bump == "none" and report.base == "abc"
    assert report.door_list == ('names:demo.current = "1"',)
    assert report.tests == () and report.evidence is None
    assert all(r["reason"] == "not measured" for r in report.skipped)
    for row in [report.units[0], report.doors, report.changed, report.skipped[0]]:
        with pytest.raises(TypeError):
            row["unknown"] = 1


def test_change_classification_uses_the_previous_release_even_after_the_merge():
    """An earlier removal is visible with an empty incremental diff."""
    after = snapshot(**{PATH: b"__all__=[]"})
    report = _static.report(make(after, after, snapshot()), "dev")
    assert report.bump == "major"
    assert report.doors == {"added": (), "changed": (), "removed": ()}
    assert [b.check for b in report.breaches] == ["form.upgrading"]


@pytest.mark.parametrize(
    ("changes", "kind"),
    [
        ({PATH: INTRO + b"__version__='1.0.0'\n"}, "none"),
        ({PATH: INTRO + b"# prose\n"}, "none"),
        ({"README.md": b"more"}, "none"),
        ({"src/demo/skills/use.md": b"shipped"}, "patch"),
        ({PATH: INTRO + b"_private=4"}, "patch"),
        ({PATH: b'__all__=["current","new"]\ncurrent=1\nnew=2'}, "minor"),
        ({PATH: INTRO.replace(b"1", b"2")}, "major"),
        ({PATH: b"__all__=list()"}, None),
    ],
)
def test_strongest_version_requirement_includes_packaged_markdown(changes, kind):
    """Distinguish version and formatting edits from functional changes and public rows."""
    after = snapshot(**changes)
    assert _static.report(make(after, release=snapshot()), "dev").bump == kind


def test_no_base_and_unavailable_index_are_explicit():
    """Skips do not create an inventory diff, release baseline or test evidence."""
    data = make(replace(snapshot(), tracked=None))
    report = _static.report(data, "dev")
    by_check = {row["check"]: row["reason"] for row in report.skipped}
    assert by_check["form.generated"] == "unreadable Git index"
    assert by_check["form.bump"] == "no release tag"
    assert by_check["report.doors"] == "no base"
    assert report.doors is report.changed is report.base is None


def test_a_staged_catalogue_cannot_hide_behind_an_untracked_worktree_deletion():
    """Membership comes from the index, while authored JSON test fixtures remain allowed."""
    before = snapshot(**{"tests/data/rules.json": b"{}"})
    extra = "src/mcp_dispatch/rules.json"
    result = _static.report(
        make(replace(before, tracked=before.tracked | {extra})), "dev"
    )
    assert [(b.check, b.file) for b in result.breaches] == [("form.generated", extra)]


def test_legacy_and_docstring_check_apply_to_the_same_diff():
    """The base's bad exports withhold only dependent comparisons."""
    before = snapshot(**{PATH: b"__all__=get_names()"})
    head = snapshot(**{"tests/test_first.py": b"def test_first(): pass"})
    result = _static.report(make(head, before, before), "dev")
    assert result.doors is None and result.door_list
    assert result.bump is None
    assert {issue.check for issue in result.breaches} == {"tests.docstring"}
    assert any(PATH in str(row["reason"]) for row in result.skipped)


_LEGACY = MANIFEST.split(b"[tool.mcp-dispatch.standard]")[0]
_METADATA = b'"""A pre-standard package."""\n__version__ = "1.0.0"\n'


@pytest.mark.parametrize("base", ["tagged", "other"])
def test_only_the_tagged_metadata_root_can_have_implicit_empty_exports(
    monkeypatch, tmp_path, base
):
    """Compare old plugins and submodules even when the import root had no API."""
    old = snapshot(
        **{
            PATH: _METADATA,
            "pyproject.toml": _LEGACY
            + b'[project.entry-points."mcp_dispatch.plugins"]\nentry="demo.api:Plugin"\n',
            "src/demo/api.py": b'__all__ = ["old"]\nold = 1\nclass Plugin: pass\n',
        }
    )

    def load(root, revision=None):
        return snapshot() if revision is None else replace(old, revision=revision)

    monkeypatch.setattr(_inputs, "snapshot", load)
    monkeypatch.setattr(
        _inputs,
        "release",
        lambda root, **kwargs: _inputs.ReleaseHistory(("1.0.0", "tagged")),
    )
    data = _static.compare(tmp_path, base)
    previous = data.previous[1]
    assert previous.roots == frozenset({"src/demo"})
    assert any("demo.api.old" in row for row in previous.inventory.rows)
    assert any("mcp_dispatch.plugins:entry" in row for row in previous.inventory.rows)
    assert _static.classification(previous, data.head) == "major"
    assert (data.base.inventory.rows is not None) == (base == "tagged")
    assert read(old).inventory.rows is None


@pytest.mark.parametrize(
    "extra", [b"public = 1", b"from .api import name", b"__all__ = dynamic()"]
)
def test_legacy_comparison_refuses_uncertain_exports(extra):
    """Any extra statement or a declared standard still requires the literal list."""
    old = snapshot(**{PATH: _METADATA + extra, "pyproject.toml": _LEGACY})
    assert read(old, prior_release=True).inventory.rows is None
    assert (
        read(snapshot(**{PATH: _METADATA}), prior_release=True).inventory.rows is None
    )


_API = "src/demo/api.py"
_BODY = b"""__all__ = ["old"]
def old(x): pass
def _send(x): return old(x)
class Plugin:
    def run(self, x): return old(x)
"""
_ENTRY = b'[project.entry-points."mcp_dispatch.plugins"]\nentry="demo.%s:Plugin"\n'
_API_LAYERS = MANIFEST.replace(b"layers=[]", b'layers=[["api"]]')
_ADOPTED = _API_LAYERS + b'legacy.files=["src/demo/api.py"]\n' + _ENTRY % b"api"
_DOORS = {
    ("doors.documented", "old"),
    ("doors.typed", "old"),
    ("doors.documented", "Plugin"),
    ("doors.documented", "Plugin.run"),
    ("doors.typed", "Plugin.run"),
}


def _adopt(entry: bytes, **original: bytes) -> set[tuple[str, str]]:
    """Report one constant adopting head against a base whose root lists nothing."""
    manifest = _LEGACY + _ENTRY % entry
    files = {PATH: b"current = 1\n", _API: _BODY, "pyproject.toml": manifest}
    base = snapshot(**(files | original))
    head = snapshot(**{_API: _BODY, "pyproject.toml": _ADOPTED})
    result = _static.report(make(head, base, base), "dev")
    assert result.doors is None and result.bump is None and result.door_list
    kinds = ("doors.", "size.", "legacy.")
    return {
        (issue.check, issue.symbol)
        for issue in result.breaches
        if issue.file == _API and issue.check.startswith(kinds)
    }


def test_original_bytes_prove_every_listed_debt_without_a_root_list() -> None:
    """Explicit exports, an entry class and a private forwarder match themselves."""
    assert _adopt(b"api") == set()


def test_a_current_export_list_does_not_prove_the_original_exports() -> None:
    """The original list named the forwarder, so both symbols changed intent."""
    swapped = _BODY.replace(b'["old"]', b'["_send"]')
    assert _adopt(b"api", **{_API: swapped}) == {
        ("doors.documented", "old"),
        ("doors.typed", "old"),
        ("size.forwarder", "_send"),
    }


def test_an_original_definition_in_another_file_does_not_prove_this_one() -> None:
    """A past re-export and entry target elsewhere prove only the local forwarder."""
    moved = _BODY.replace(b"def old(x): pass", b"from .impl import old")
    impl = b"def old(x): pass\nclass Plugin:\n    def run(self, x): pass\n"
    assert _adopt(b"impl", **{_API: moved, "src/demo/impl.py": impl}) == _DOORS


_BARE = b"current = 1\n"
_DEBT = (
    b'__all__ = ["old"]\ndef old(x):\n    return x\ndef _send(x):\n    return str(x)\n'
)
_TYPED = ("doors.typed", "old")
_OLD = {("doors.documented", "old"), _TYPED}
_DEBTS = _OLD | {("size.forwarder", "_send")}
_FIRST = _API_LAYERS + b'legacy.files = ["src/demo/api.py"]\n'
_BASE = {PATH: _BARE, "pyproject.toml": _LEGACY, _API: _DEBT}
_HEAD = {"pyproject.toml": _FIRST, _API: _DEBT}


_LIMITS: dict[str, tuple[dict[str, bytes], dict[str, bytes], set[tuple[str, str]]]] = {
    # Only the absence of the root declaration admits recovery.
    "nonliteral root": ({PATH: b"__all__ = sorted(globals())\n"}, {}, _DEBTS),
    "imported root": ({PATH: b"from .api import __all__\n"}, {}, _DEBTS),
    "attribute root": (
        {PATH: b"import sys\nsys.modules[__name__].__all__ = []\n"},
        {},
        _DEBTS,
    ),
    "keyword root": ({PATH: b"vars().update(__all__=[])"}, {}, _DEBTS),
    "capture root": ({PATH: b"match v:\n    case __all__: pass"}, {}, _DEBTS),
    "dynamic attributes": ({PATH: b"def __getattr__(name): return []"}, {}, _DEBTS),
    "indirect root": ({PATH: b'globals()["__all__"] = names()'}, {}, _DEBTS),
    "computed module assignment": (
        {PATH: b'import sys\nsys.modules[__name__].__setattr__("__all" + "__", [])'},
        {},
        _DEBTS,
    ),
    "computed assignment through helper": (
        {PATH: b'from external import update\nupdate("__al" + "l__", [])'},
        {},
        _DEBTS,
    ),
    "possible global": ({PATH: b"def update():\n    global __all__"}, {}, _DEBTS),
    "malformed tool value": (
        {"pyproject.toml": b"tool=2\n" + _LEGACY},
        {},
        _DEBTS,
    ),
    "star import": ({PATH: b"from .api import *"}, {}, _DEBTS),
    "conditional": ({PATH: b"if live: __all__=[]"}, {}, _DEBTS),
    "mutation": ({PATH: b'__all__ = []\n__all__.append("one")'}, {}, _DEBTS),
    "invalid submodule": ({_API: _DEBT.replace(b'"old"', b'"old", 1')}, {}, _DEBTS),
    "unparsable sibling": ({"src/demo/broken.py": b"("}, {}, _DEBTS),
    "unresolved export": ({_API: _DEBT.replace(b"def old", b"def gone")}, {}, _DEBTS),
    "other root": ({"src/second/__init__.py": b"__all__=make()"}, {}, _DEBTS),
    "malformed standard": (
        {"pyproject.toml": _LEGACY + b"[tool.mcp-dispatch]\nstandard=false\n"},
        {},
        _DEBTS,
    ),
    "missing initializer": ({"src/second/plugin.py": b"pass"}, {}, _DEBTS),
    "bad metadata": (
        {"pyproject.toml": _LEGACY + b"[project.scripts]\nrun=42\n"},
        {},
        _DEBTS,
    ),
    "malformed tool": (
        {"pyproject.toml": _LEGACY + b"[tool]\nmcp-dispatch = 1"},
        {},
        _DEBTS,
    ),
    "malformed namespace": (
        {
            "pyproject.toml": b"[project]\nname='demo'\n[tool.mcp-dispatch]\nstandard = 7"
        },
        {},
        _DEBTS,
    ),
    "unreadable project": ({"pyproject.toml": b"["}, {}, _DEBTS),
    "configured base": ({"pyproject.toml": MANIFEST}, {}, _DEBTS),
    # Proof must match the exact file, symbol and check.
    "moved file": ({_API: b"", "src/demo/prior.py": _DEBT}, {}, _DEBTS),
    "renamed": ({}, {_API: _DEBT.replace(b"old", b"new")}, {("doors.typed", "new")}),
    "new check": ({_API: _DEBT.replace(b"(x)", b"(x: int) -> int", 1)}, {}, {_TYPED}),
    "newly declared": ({_API: _DEBT.replace(b"__all__", b"names")}, {}, _OLD),
    # Head validation and the shrinking list keep their existing findings.
    "undeclared head": ({}, {PATH: _BARE}, {("doors.literal", "__all__")}),
    "growth": ({}, {_API: _DEBT + b"extra = 1\n"}, _DEBTS | {("legacy.grew", "")}),
    "stale": ({}, {_API: b"__all__ = []\n"}, {("legacy.stale", "")}),
}


@pytest.mark.parametrize("limit", _LIMITS)
def test_recovery_stops_at_any_doubt_about_the_base_or_drift_at_the_head(
    limit: str,
) -> None:
    """Doubt about the base or drift at the head leaves each named finding blocking."""
    base, head, visible = _LIMITS[limit]
    data = make(snapshot(**(_HEAD | head)), snapshot(**(_BASE | base)))
    report = _static.report(data, "dev")
    assert visible <= {(b.check, b.symbol) for b in report.breaches}


def test_two_missing_roots_preserve_explicit_submodule_obligations() -> None:
    """Keep obligations from a sibling using the real sources for both roots."""
    extra = {"src/second/__init__.py": b"__all__ = []", "src/second/py.typed": b""}
    old = snapshot(**(_BASE | extra | {"src/second/__init__.py": b""}))
    new = snapshot(
        **(_HEAD | extra | {"pyproject.toml": _FIRST.replace(b'"api"', b'"demo.api"')})
    )
    result = _static.report(make(new, old, old), "dev")
    assert result.doors is None and result.bump is None
    assert result.door_list and not result.breaches


def test_a_missing_history_or_an_unrelated_tag_cannot_supply_proof() -> None:
    """Keep checks, skips and the unavailable development comparison distinct."""
    head = snapshot(**_HEAD)
    old = snapshot(**_BASE)
    no_base = _static.report(make(head, release=old), "dev")
    assert no_base.base is None and no_base.doors is None
    assert any(
        r["check"] == "report.doors" and r["reason"] == "no base"
        for r in no_base.skipped
    )
    data = make(head, replace(old, revision=None), old)
    result = _static.report(data, "dev")
    assert {(b.check, b.symbol) for b in result.breaches} >= _DEBTS


@pytest.mark.parametrize(
    ("omitted", "body", "symbol"),
    [
        (b"from .api import send", b"def send(x): return str(x)", "send"),
        (b"from .api import send as route", b"def send(x): return str(x)", "send"),
        (
            b"from .api import Transport",
            b"class Transport:\n    def run(self, x): return str(x)",
            "Transport.run",
        ),
        (
            b"if loaded:\n    from .api import send",
            b"def send(x): return str(x)",
            "send",
        ),
    ],
)
def test_a_root_binding_does_not_prove_a_function_private(omitted, body, symbol):
    """The missing root list leaves locally re-exportable definitions uncertain."""
    base = snapshot(**{PATH: omitted, _API: body, "pyproject.toml": _LEGACY})
    head = snapshot(**{_API: body, "pyproject.toml": _FIRST})
    result = _static.report(make(head, base), "dev")
    assert ("size.forwarder", symbol) in {(b.check, b.symbol) for b in result.breaches}


def test_the_missing_initializer_list_cannot_prove_its_own_functions_private():
    """Replacing a statement at constant size must not bless a formerly public wrapper."""
    body = b"def send(x): return str(x)\n"
    base = snapshot(**{PATH: body + b"constant = 1", "pyproject.toml": _LEGACY})
    head = snapshot(
        **{
            PATH: body + b"__all__ = []",
            "pyproject.toml": MANIFEST + b'legacy.files=["src/demo/__init__.py"]\n',
        }
    )
    result = _static.report(make(head, base), "dev")
    assert ("size.forwarder", "send") in {(b.check, b.symbol) for b in result.breaches}


@pytest.mark.parametrize(
    "file", ["src/demo/vendor", "src/demo/tool.py", "src/other", "src", "src/demo"]
)
def test_a_source_link_leaves_the_original_snapshot_incomplete(file):
    """A missing group of historical sources cannot establish a symbol's status."""
    base = replace(snapshot(**_BASE), breaches=(_inputs._issue(file),))
    report = _static.report(make(snapshot(**_HEAD), base), "dev")
    assert {(b.check, b.symbol) for b in report.breaches} >= _DEBTS


def test_an_unrelated_snapshot_fault_does_not_invalidate_source_proof():
    """Only omitted sources can change the file evidence for this inventory."""
    base = replace(snapshot(**_BASE), breaches=(_inputs._issue("deploy/data"),))
    report = _static.report(make(snapshot(**_HEAD), base), "dev")
    assert not report.breaches


def test_a_configured_predecessor_cannot_be_used_for_a_second_entry():
    """Losing the table after an earlier configured release cannot restart adoption."""
    head = snapshot(**_HEAD)
    base = snapshot(**_BASE)
    report = _static.report(make(head, base, snapshot(**_HEAD)), "dev")
    assert {(b.check, b.symbol) for b in report.breaches} >= _DEBTS


def test_a_root_import_withholds_only_the_uncertain_forwarder():
    """Other private forwarding and explicit submodule quality remain provable."""
    code = _DEBT + b"def send(x): return str(x)\n"
    base = snapshot(**(_BASE | {PATH: b"from .api import send", _API: code}))
    head = snapshot(**(_HEAD | {_API: code}))
    report = _static.report(make(head, base), "dev")
    assert [(b.check, b.symbol) for b in report.breaches] == [
        ("size.forwarder", "send")
    ]


def test_an_indirect_class_binding_hides_the_inherited_forwarder():
    """Follow re-exports and inherited members in the absence of a root list."""
    code = b"class Parent:\n    def go(self, x): return str(x)\n"
    base = snapshot(
        **(
            _BASE
            | {
                PATH: b"from .bridge import Child",
                _API: code,
                "src/demo/bridge.py": b"from .api import Parent\nclass Child(Parent): pass",
            }
        )
    )
    head = snapshot(**(_HEAD | {_API: code}))
    report = _static.report(make(head, base), "dev")
    assert ("size.forwarder", "Parent.go") in {
        (b.check, b.symbol) for b in report.breaches
    }


def test_measurement_does_not_change_base_proof_or_erase_other_results():
    """Entry and measurement keep unrelated faults, comparisons and actual rows."""
    from mcp_dispatch.standard._measurement import Measurement

    base = snapshot(**_BASE)
    measured = Measurement((_inputs._issue("test.txt"),), (), (), ())
    observed = _static.Observations(measured, {"incomplete": ()})
    result = _static.report(make(snapshot(**_HEAD), base, base), "dev", observed)
    assert result.breaches == measured.breaches
    assert result.door_list and result.doors is None and result.bump is None


@pytest.mark.parametrize(
    "root",
    [
        b"from .api import send",
        b"from .api import send as public",
        b"from . import api\nsend = api.send",
        b"import demo.api\nsend = demo.api.send",
    ],
)
def test_a_same_named_submodule_cannot_hide_a_reexportable_function(root):
    """Do not presume a submodule wins over an explicit package binding."""
    body = b"def send(x): return str(x)\n"
    path = "src/demo/api/__init__.py"
    package = {path: body, "src/demo/api/send.py": b"pass"}
    base = snapshot(**package, **{PATH: root, "pyproject.toml": _LEGACY})
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api", "api.send"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert ("size.forwarder", path, "send") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


def test_a_same_named_submodule_cannot_mask_an_imported_binding():
    """Follow a second re-export even if the package also owns that module."""
    path = "src/demo/api/send.py"
    package = {
        path: b"def send(x): return str(x)\n",
        "src/demo/api/__init__.py": b"from .send import send",
    }
    base = snapshot(
        **package, **{PATH: b"from .api import send", "pyproject.toml": _LEGACY}
    )
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["api.send"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert ("size.forwarder", path, "send") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


def test_an_initializer_subclass_can_surface_an_inherited_method():
    """A public subclass could expose its inherited method as a public door."""
    body = b"class Parent:\n    def go(self, x): return str(x)\n"
    base = snapshot(
        **{
            PATH: b"from .api import Parent\nclass Child(Parent): pass",
            _API: body,
            "pyproject.toml": _LEGACY,
        }
    )
    head = snapshot(**{_API: body, "pyproject.toml": _FIRST})
    result = _static.report(make(head, base), "dev")
    assert ("size.forwarder", "Parent.go") in {
        (b.check, b.symbol) for b in result.breaches
    }


@pytest.mark.parametrize(
    "manifest",
    [b"[", _LEGACY + b"[tool.mcp-dispatch]\nstandard = true\n", b"tool=2\n" + _LEGACY],
)
def test_a_malformed_predecessor_cannot_confirm_first_adoption(manifest):
    """Treat an unreadable prior release configuration as unknown, never absent."""
    prior = snapshot(**(_BASE | {"pyproject.toml": manifest}))
    data = make(snapshot(**_HEAD), snapshot(**_BASE), prior)
    report = _static.report(data, "dev")
    assert {(b.check, b.symbol) for b in report.breaches} >= _DEBTS


@pytest.mark.parametrize(
    "metadata",
    [
        b"from pkgutil import extend_path\n__path__=extend_path(__path__, __name__)",
        b"from importlib.metadata import version as v\ntry:\n    __version__=v('demo')\nexcept KeyError:\n    __version__='1'",
        b"from __future__ import annotations",
        b'"""Package."""\n__version__="0.1.0"',
    ],
)
def test_metadata_only_roots_preserve_original_file_evidence(metadata):
    """Common version discovery and namespace setup leave exports undeclared."""
    base = snapshot(**(_BASE | {PATH: metadata}))
    report = _static.report(make(snapshot(**_HEAD), base), "dev")
    assert not report.breaches and report.doors is None


@pytest.mark.parametrize(
    ("route", "facade"),
    [
        (b"from .api import send", b"from .send import *"),
        (b"from .bridge import send", b"from .send import *"),
        (b"from .api import send", b"from .send import send as _f\nsend=_f"),
        (b"from .api import send", b"from . import send as _m\nsend=_m.send"),
    ],
)
def test_an_opaque_intermediate_reexport_keeps_the_forwarder_blocking(route, facade):
    """Do not treat an imprecise package binding as a known private function."""
    path = "src/demo/api/send.py"
    package = {
        path: b"def send(x): return str(x)\n",
        "src/demo/api/__init__.py": facade,
        "src/demo/bridge.py": b"from .api import send",
    }
    base = snapshot(**package, **{PATH: route, "pyproject.toml": _LEGACY})
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["bridge"], ["api"], ["api.send"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert ("size.forwarder", path, "send") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


def test_a_plain_definition_does_not_invalidate_unrelated_evidence():
    """A plain root function leaves a different module's private work provable."""
    base = snapshot(**(_BASE | {PATH: b"def unrelated(): pass"}))
    result = _static.report(make(snapshot(**_HEAD), base), "dev")
    assert result.doors is None and not result.breaches


@pytest.mark.parametrize(
    ("code", "symbol"),
    [
        (b"def _send(x): return str(x)\nsend=_send", "_send"),
        (b"def _send(x): return str(x)\nsend: object = _send", "_send"),
        (
            b"class Parent:\n    def go(self, x): return str(x)\nsend=Parent",
            "Parent.go",
        ),
    ],
)
def test_a_facade_alias_never_establishes_private_status(code, symbol):
    """A possible binding is still uncertain behind an assignment in a leaf."""
    base = snapshot(**(_BASE | {PATH: b"from .api import send", _API: code}))
    result = _static.report(make(snapshot(**(_HEAD | {_API: code})), base), "dev")
    assert ("size.forwarder", symbol) in {(b.check, b.symbol) for b in result.breaches}


@pytest.mark.parametrize("file", ["other", "other/hidden", "lib"])
def test_a_broken_path_under_an_additional_source_root_blocks_evidence(file):
    """A discovery prefix can contain a missing package even outside src."""
    settings = b'[tool.setuptools.packages.find]\nwhere = ["other","lib/python"]\n'
    base = snapshot(**(_BASE | {"pyproject.toml": _LEGACY + settings}))
    broken = replace(base, breaches=(_inputs._issue(file),))
    report = _static.report(make(snapshot(**_HEAD), broken), "dev")
    assert {(b.check, b.symbol) for b in report.breaches} >= _DEBTS


_HELPER = b"from external import update\n"
_UPDATE = b'update("__al" + "l__", [])'
_IMPORT_TIME: dict[str, bytes] = {
    # A class body statement runs once, while the package is imported.
    "class body": b"class Hook:\n    %s\n",
    # A class keyword is evaluated before the class object exists.
    "class keyword": b"class Hook(metaclass=%s):\n    pass\n",
    # A default is evaluated when the def statement runs, before any call.
    "positional default": b"def later(x=%s):\n    return x\n",
    # Keyword-only defaults sit in a separate field of the syntax tree.
    "keyword-only default": b"def later(*, x=%s):\n    return x\n",
    # A method default is evaluated inside the class body at import.
    "method default": b"class Hook:\n    def run(self, x=%s):\n        return x\n",
}
_DEFINED = (
    _HELPER
    + b"class Hook:\n    def run(self, x=None, *, y=1):\n        return x\n"
    + b"def later(x=None, *, y=1):\n    return x\n"
)


@pytest.mark.parametrize("place", _IMPORT_TIME)
def test_import_time_execution_in_a_definition_withholds_first_entry_credit(
    place: str,
) -> None:
    """A computed helper call run while importing the base root leaves doubt."""
    root = _HELPER + _IMPORT_TIME[place] % _UPDATE
    base = snapshot(**(_BASE | {PATH: root}))
    report = _static.report(make(snapshot(**_HEAD), base), "dev")
    assert {(b.check, b.symbol) for b in report.breaches} >= _DEBTS


def test_definitions_that_run_nothing_keep_first_entry_credit() -> None:
    """Constant defaults and uncalled bodies leave the unchanged debts provable."""
    base = snapshot(**(_BASE | {PATH: _DEFINED}))
    report = _static.report(make(snapshot(**_HEAD), base), "dev")
    assert report.doors is None and not report.breaches


def test_a_submodule_alias_can_bind_the_packages_same_named_function() -> None:
    """The package rebinds the name to its function, which the alias may export."""
    path = "src/demo/api/send.py"
    package = {
        path: b"def send(x): return str(x)\n",
        "src/demo/api/__init__.py": b"from .send import send",
    }
    root = b"import demo.api.send as send"
    base = snapshot(**package, **{PATH: root, "pyproject.toml": _LEGACY})
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["api.send"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert ("size.forwarder", path, "send") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


def test_an_unshadowed_submodule_alias_keeps_its_evidence() -> None:
    """An empty package leaves the alias a module, so the forwarder stays proven."""
    path = "src/demo/api/send.py"
    package = {
        path: b"def send(x): return str(x)\n",
        "src/demo/api/__init__.py": b"",
    }
    root = b"import demo.api.send as send"
    base = snapshot(**package, **{PATH: root, "pyproject.toml": _LEGACY})
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["api.send"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    found = {(b.check, b.file, b.symbol) for b in report.breaches}
    assert ("size.forwarder", path, "send") not in found
    assert ("legacy.stale", path, "") not in found


@pytest.mark.parametrize(
    "intermediate",
    [
        b"from .core import *",
        b"from . import core\ndef __getattr__(name): return getattr(core, name)",
    ],
)
def test_an_unresolved_parent_behind_a_star_or_hook_keeps_its_forwarder_blocking(
    intermediate: bytes,
) -> None:
    """A root subclass may expose a method whose parent arrives by star or hook."""
    path = "src/demo/core.py"
    package = {
        path: b"class Parent:\n    def go(self, x): return str(x)\n",
        "src/demo/bridge.py": intermediate,
        _API: b"from .bridge import Parent\nclass Child(Parent): pass",
    }
    root = b"from .api import Child"
    base = snapshot(**package, **{PATH: root, "pyproject.toml": _LEGACY})
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["bridge"], ["core"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert ("size.forwarder", path, "Parent.go") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


_ERRORS, _BRIDGE = "src/demo/errors.py", "src/demo/bridge.py"
_CLASS = b"class DemoError(%s):\n    pass\n"
_REEXPORT = {PATH: b"from .errors import DemoError\n"}
_HOOK = {_BRIDGE: b"def __getattr__(name): return name\n"}
_OUTSIDE: dict[str, dict[str, bytes]] = {
    "builtin error": {PATH: _CLASS % b"Exception"},
    "object": {PATH: _CLASS % b"object"},
    "imported name": {PATH: b"from external import Base\n" + _CLASS % b"Base"},
    "renamed import": {
        PATH: b"from external import Base as Parent\n" + _CLASS % b"Parent"
    },
    # A dotted base is not plain in an initializer, so the root re-exports it.
    "module alias": _REEXPORT
    | {_ERRORS: b"import external as ext\n" + _CLASS % b"ext.Base"},
}
_INSIDE: dict[str, dict[str, bytes]] = {
    "star can supply builtin": _REEXPORT
    | {
        _BRIDGE: b"from external import Marker as Exception\n",
        _ERRORS: b"from .bridge import *\n" + _CLASS % b"Exception",
    },
    # The module rebinds a builtin name before the class statement reads it.
    "rebound builtin": _REEXPORT
    | {_ERRORS: b'TimeoutError = type("T", (), {})\n' + _CLASS % b"TimeoutError"},
    # A builtin name imported from a hooked sibling is no longer the builtin.
    "shadowed builtin": _REEXPORT
    | _HOOK
    | {_ERRORS: b"from .bridge import TimeoutError\n" + _CLASS % b"TimeoutError"},
    # The alias spelling of the external case, bound inside the package.
    "hooked alias": _REEXPORT
    | _HOOK
    | {_ERRORS: b"from . import bridge as ext\n" + _CLASS % b"ext.Base"},
}


@pytest.mark.parametrize("case", _OUTSIDE)
def test_a_base_from_outside_the_package_keeps_first_entry_credit(case: str) -> None:
    """A builtin or third-party parent cannot add a member from a listed file."""
    assert _adopt(b"api", **_OUTSIDE[case]) == set()


@pytest.mark.parametrize("case", _INSIDE)
def test_an_unresolved_base_inside_the_package_withholds_first_entry_credit(
    case: str,
) -> None:
    """A rebound builtin name or a hooked sibling may still supply a listed method."""
    assert _adopt(b"api", **_INSIDE[case]) >= _DOORS | {("size.forwarder", "_send")}


@pytest.mark.parametrize(
    "binding",
    [
        b"TimeoutError, _spare = Parent, None",
        b"for TimeoutError in [Parent]: pass",
        b"if (TimeoutError := Parent): pass",
        b"from external import Other as TimeoutError\nTimeoutError, _ = Parent, 0",
        b"from external import Other as Alias\nAlias, _ = Parent, 0\nTimeoutError = Alias",
        b"match [Parent]:\n    case [TimeoutError]: pass",
    ],
)
def test_a_rebound_parent_is_not_a_proven_external_base(binding: bytes) -> None:
    """A missing simple-name binding cannot prove the method was private."""
    path = "src/demo/core.py"
    package = {
        path: b"class Parent:\n    def go(self, x): return str(x)\n",
        _API: b"from .core import Parent\n"
        + binding
        + b"\nclass Child(TimeoutError): pass",
    }
    base = snapshot(
        **package, **{PATH: b"from .api import Child", "pyproject.toml": _LEGACY}
    )
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["core"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert report.doors is None
    assert ("size.forwarder", path, "Parent.go") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


@pytest.mark.parametrize("route", ["conditional", "indirect", "wildcard"])
def test_a_guarded_parent_import_does_not_prove_a_method_was_private(
    route: str,
) -> None:
    """The fallback to an external module may never have executed."""
    path = "src/demo/core.py"
    guarded = b"try:\n    from .core import Parent\nexcept ImportError:\n    from external import Parent\n"
    routes = {
        "conditional": guarded,
        "indirect": b"from .bridge import Parent\n",
        "wildcard": b"from external import Parent\nfrom .core import *\n",
    }
    package = {
        path: b"class Parent:\n    def go(self, x): return str(x)\n",
        _BRIDGE: guarded if route == "indirect" else b"",
        _API: routes[route] + b"class Child(Parent): pass\n",
    }
    base = snapshot(
        **package, **{PATH: b"from .api import Child", "pyproject.toml": _LEGACY}
    )
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["bridge"], ["core"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert report.doors is None
    assert ("size.forwarder", path, "Parent.go") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


_ALTERNATIVES = b"try:\n    from .core import Parent as Base\nexcept ImportError:\n    from .core import Stub as Base\n"
_FALLBACK = _ALTERNATIVES.replace(b".core import Stub as", b"external import Stub as")
_BRIDGED = b"from .bridge import Base\n"
_RENAME = b"from .core import Parent, Stub as Base\nBase, spare = Parent, None\n"
_SUBCLASS = b"class Child(Base): pass\n"
_AFTER = _SUBCLASS + b"from external import Base\n"


@pytest.mark.parametrize(
    ("bridge", "api"),
    [
        (b"", _RENAME + _SUBCLASS),
        (b"", _ALTERNATIVES + _SUBCLASS),
        (b"", _FALLBACK + _AFTER),
        (
            b"",
            b"import sys\nif sys.version_info >= (3, 12):\n    from .core import Parent as Base\nelse:\n    from .core import Stub as Base\n"
            + _SUBCLASS,
        ),
        (_RENAME, _BRIDGED + _SUBCLASS),
        (_RENAME, b"from .bridge import Base as Child\n"),
        (_RENAME + b'__all__ = ["Base"]\n', b"from .bridge import Base as Child\n"),
        (
            b"from .core import *\nfrom .core import Stub as Base\n",
            _BRIDGED + _SUBCLASS,
        ),
        (_ALTERNATIVES, _BRIDGED + _SUBCLASS),
        (_FALLBACK, _BRIDGED + _AFTER),
        (_RENAME, b"from . import bridge\nclass Child(bridge.Base): pass\n"),
        (
            b"",
            b"from .core import Parent\nclass Base: pass\nBase, spare = Parent, None\n"
            + _SUBCLASS,
        ),
        (
            b"",
            b"from .core import Parent as Base\nfrom .core import Stub as Base\n"
            + _SUBCLASS,
        ),
    ],
)
def test_a_rebound_local_parent_does_not_prove_a_method_was_private(
    bridge: bytes, api: bytes
) -> None:
    """Prove the base in effect at class creation across each import hop."""
    path = "src/demo/core.py"
    package = {
        path: b"class Parent:\n    def go(self, x): return str(x)\nclass Stub: pass\n",
        _BRIDGE: bridge,
        _API: api,
    }
    base = snapshot(
        **package, **{PATH: b"from .api import Child", "pyproject.toml": _LEGACY}
    )
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["api"], ["bridge"], ["core"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert report.doors is None
    assert ("size.forwarder", path, "Parent.go") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }


@pytest.mark.parametrize(
    "route",
    [
        b"class Base: pass\n",
        b"from .bridge import Base\n",
        b"from .errors import Base\n",
    ],
)
def test_an_unambiguous_local_parent_preserves_unrelated_entry_credit(
    route: bytes,
) -> None:
    """A stable local parent can be proved through a direct re-export."""
    package = {
        PATH: b"from .another import Child\n",
        "src/demo/another.py": route + _SUBCLASS,
        _BRIDGE: b"from .errors import Base\n",
        _ERRORS: b"class Base: pass\n",
    }
    assert _adopt(b"api", **package) == set()


@pytest.mark.parametrize(
    "route",
    [
        b"from .api import send",
        b"from .bridge import send",
    ],
)
@pytest.mark.parametrize(
    "mutation",
    [
        b"send, spare = relay, None",
        b"for send in [relay]: pass",
        b"if (send := relay): pass",
        b"match [relay]:\n    case [send]: pass",
        b"[send] = [relay]",
    ],
)
def test_an_uncertain_reexport_cannot_make_a_function_private(
    route: bytes, mutation: bytes
) -> None:
    """Check all direct and indirect writes, including targets omitted by the index."""
    path = "src/demo/core.py"
    package = {
        path: b"def relay(x): return str(x)\ndef stub(x): pass\n",
        _BRIDGE: b"from .api import send\n",
        _API: b"from .core import relay, stub as send\n" + mutation + b"\n",
    }
    base = snapshot(**package, **{PATH: route, "pyproject.toml": _LEGACY})
    manifest = _FIRST.replace(_API.encode(), path.encode()).replace(
        b'["api"]', b'["bridge"], ["api"], ["core"]'
    )
    head = snapshot(**package, **{"pyproject.toml": manifest})
    report = _static.report(make(head, base), "dev")
    assert report.doors is None
    assert ("size.forwarder", path, "relay") in {
        (b.check, b.file, b.symbol) for b in report.breaches
    }
