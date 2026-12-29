"""Read the wheel's catalogue without a live project or development tools."""

import base64
import hashlib
import importlib
import json
import re
import sys
import threading
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from mcp_dispatch import DispatchError, _guides, cli
from tests.helpers import TRIALS

REMINDER = (
    "Commit the source declarations, tests and intentional fixtures. "
    "Do not commit generated catalogues, inventories or reports."
)


def canonical(obj):
    return json.dumps(
        obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    ).encode()


def record(**change):
    fields = {
        "id": "size.demo",
        "title": "Short café",
        "check": "size.demo",
        "judge": "standard.run",
        "applicability": "Source",
        "values": {"limit": 7},
        "requirement": "Keep seven.",
        "rationale": "Easy to count.",
        **change,
    }
    return signed(fields)


def signed(fields):
    return {**fields, "revision": hashlib.sha256(canonical(fields)).hexdigest()}


def document(**change):
    return canonical(
        {
            "schema": 1,
            "version": "1.0.0",
            "owner": "mcp-dispatch",
            "records": [record()],
            **change,
        }
    )


@pytest.fixture
def installed(tmp_path, monkeypatch):
    folder = tmp_path / "lib"
    package = folder / "mcp_dispatch"
    package.mkdir(parents=True)
    metadata = folder / "mcp_dispatch-1.0.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Name: mcp-dispatch\nVersion: 1.0.0\n", encoding="utf-8"
    )
    path = package / "rules.json"
    data = document()
    path.write_bytes(data)
    digest = (
        base64.urlsafe_b64encode(hashlib.sha256(data).digest()).decode().rstrip("=")
    )
    (metadata / "RECORD").write_text(
        f"mcp_dispatch/rules.json,sha256={digest},{len(data)}\n", encoding="utf-8"
    )
    monkeypatch.setattr(_guides, "__file__", str(package / "_guides.py"))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "pyproject.toml").write_text("invalid [", encoding="utf-8")
    (tmp_path / "rules.json").write_bytes(b"{}")
    return path, metadata


def test_topics_are_available_before_a_project_exists(installed, capsys):
    """The package index lists installed rule IDs and the other topics by task."""
    for name in ("package", "spec", "testing"):
        assert cli.main(["guide", name]) == 0
        out, err = capsys.readouterr()
        assert not err and out.startswith("# ")
        if name != "spec":
            assert REMINDER in out
        if name == "package":
            assert "size.demo" in out and "mcp-dispatch init stock-room" in out
            assert all(f"guide {topic}" in out for topic in cli.GUIDES)
            assert '[tool.uv]\nexclude-newer = "P2D"' in out
            assert "Keep version numbers out of prose" in out
            assert "pyproject.toml" in out and "importlib.metadata.version" in out
            assert "--uploaded-prior-to P2D" in out
            assert "SHA-256" in out and "verified local file" in out
        if name == "spec":
            assert "slice.full" in out
            for handle in ("me8889541", "me8889696", "me8890776"):
                assert handle not in out


def test_rule_shows_the_verified_wording_and_identifiers(installed, capsys):
    """Render the exact permanent identity and content including Unicode."""
    assert cli.main(["guide", "rule", "size.demo"]) == 0
    out, err = capsys.readouterr()
    assert not err
    for value in (
        "mcp-dispatch/size.demo",
        "limit = 7",
        "standard.run",
        "Easy to count.",
        "Short café",
        record()["revision"],
    ):
        assert value in out
    assert cli.main(["guide", "rule", "missing"]) == 1
    assert "guide package" in capsys.readouterr().err


def test_retired_rules_never_redirect_to_active_successors(monkeypatch):
    """An old citation displays the retirement explicitly."""
    retired = signed({"id": "old", "retired": True, "successors": ["size.demo"]})
    data = document(records=[retired, record()])
    monkeypatch.setattr(_guides, "_installed", lambda: ("1.0.0", data))
    text = _guides.rule("mcp-dispatch/old")
    assert "Retired" in text and "Successor mcp-dispatch/size.demo" in text
    assert record()["title"] not in text


@pytest.mark.parametrize(
    "data",
    [
        b"invalid",
        document() + b"\n",
        document(schema=2),
        document(schema=True),
        document(owner="wrong"),
        document(version="0.1.0"),
        document(records=[]),
        document(records=[None]),
        document(records=[record(), record()]),
        document(records=[record(id="")]),
        document(records=[{**record(), "revision": "bad"}]),
        document(records=[record(values={"limit": True})]),
        document(records=[record(judge="")]),
        document(
            records=[signed({"id": "old", "retired": True, "successors": ["absent"]})]
        ),
        document(records=[signed({"id": "old", "retired": True, "successors": {}})]),
    ],
)
def test_bad_catalogues_give_no_rule_text(data, monkeypatch, capsys):
    """A broken resource is an installation error even for a known ID."""
    monkeypatch.setattr(_guides, "_installed", lambda: ("1.0.0", data))
    assert cli.main(["guide", "rule", "size.demo"]) == 2
    out, err = capsys.readouterr()
    assert not out and "Reinstall" in err


@pytest.mark.parametrize("kind", ["digest", "record", "missing", "symlink"])
def test_wheel_inventory_is_required_even_for_well_formed_rules(
    installed, kind, capsys
):
    """Refuse missing and substituted resources including a link outside the wheel."""
    path, metadata = installed
    if kind == "digest":
        path.write_bytes(document(records=[record(title="Changed")]))
    if kind == "record":
        (metadata / "RECORD").unlink()
    if kind == "missing":
        path.unlink()
    if kind == "symlink":
        moved = path.rename(path.parent.parent / "outside.json")
        path.symlink_to(moved)
    assert cli.main(["guide", "package"]) == 2
    out, err = capsys.readouterr()
    assert not out and "RECORD" in err


@pytest.mark.parametrize("args", [["guide", "rule"], ["guide", "host", "extra"]])
def test_only_rule_takes_an_id(args):
    """Guide syntax errors fail before any resource lookup."""
    with pytest.raises(SystemExit) as exc:
        cli.main(args)
    assert exc.value.code == 2


def test_scoped_host_guide_confirms_writes_after_the_transaction():
    """Execute the published factory and distinguish receipts from rollback."""
    examples = re.findall(r"^```python\n(.*?)^```$", cli.guide("host"), re.S | re.M)
    scope: dict[str, Any] = {}
    (code,) = [code for code in examples if "def scoped(" in code]
    exec(code, scope)
    account, storage = Mock(), Mock()
    tx = MagicMock()
    storage.transaction.return_value = tx
    host = scope["scoped"](account, storage)
    bound = Mock()
    bound.tool.writes = True
    bound.invoke.return_value = "saved"
    tx.receipt = "confirmed"
    result = host.run(bound)
    assert (result.status, result.receipt, result.payload) == (
        "committed",
        "confirmed",
        "saved",
    )
    tx.authorize.assert_called_once_with(bound)
    bound.invoke.assert_called_once_with(tx.books)
    tx.__exit__.assert_called_once()
    bound.invoke.side_effect = DispatchError("Conflict", "stale")
    tx.rolled_back = True
    assert host.run(bound).retry == "reread"
    tx.rolled_back = False
    assert host.run(bound).status == "unknown"


def test_trial_server_passes_a_scoped_host_to_the_adapter(stock, tmp_path, monkeypatch):
    """Run the reference action and refusal locally without starting a server."""
    monkeypatch.syspath_prepend(str(TRIALS / "template/src"))
    module = importlib.import_module("labkit.host")
    try:
        d = module.dispatch()
        d.add("stock", stock)
        file = tmp_path / "labkit.json"
        host = module.request_host(file, threading.Lock())
        args = {"path": "stock/set", "item": "gloves", "count": 5}
        (written,) = d.execute("create", args, host=host)
        assert written.status == "committed" and written.receipt
        before = file.read_bytes()
        (denied,) = d.execute("create", {**args, "count": -1}, host=host)
        assert denied.status == "refused" and file.read_bytes() == before
        (read,) = d.execute("get", {"path": "stock/show", "item": "gloves"}, host=host)
        assert read.status == "read" and "5 pieces" in read.payload
        assert file.read_bytes() == before
        server = Mock()
        monkeypatch.setattr(module, "dispatch", lambda: server)
        module.main()
        assert callable(server.server.call_args.kwargs["host"])
    finally:
        for name in ("labkit.store", "labkit.host", "labkit"):
            sys.modules.pop(name, None)


def test_local_example_supplies_the_fixture_at_invocation_and_keeps_payload_text():
    """The MCP factory returns a Host and each invocation creates its own State."""
    (code,) = [
        part
        for part in re.findall(
            r"^```python\n(.*?)^```$", cli.guide("host"), re.S | re.M
        )
        if "def local_request" in part
    ]
    scope: dict[str, Any] = {"State": object, "dispatch": Mock()}
    exec(code, scope)
    scope["server"]()
    factory = scope["dispatch"].return_value.server.call_args.kwargs["host"]
    host = factory(None)
    bound = Mock()
    bound.tool.writes = False
    bound.invoke.return_value = "[error:Message]"
    first = host.run(bound)
    assert (first.status, first.payload) == ("read", "[error:Message]")
    bound.tool.writes = True
    assert host.run(bound).receipt.startswith("local-")
    assert bound.invoke.call_args_list[0].args[0] is not bound.invoke.call_args.args[0]


def test_editable_checkout_guide_package_and_rule_work_without_record(
    tmp_path, monkeypatch, capsys
):
    """Live editable checkouts generate canonical rules when RECORD is absent."""
    assert cli.main(["guide", "package"]) == 0
    out, err = capsys.readouterr()
    assert not err and "size.function" in out and "size.file" in out
    assert cli.main(["guide", "rule", "size.file"]) == 0
    rule_out, rule_err = capsys.readouterr()
    assert (
        not rule_err
        and "mcp-dispatch/size.file" in rule_out
        and "limit = 400" in rule_out
    )
    isolated = tmp_path / "other" / "mcp_dispatch"
    isolated.mkdir(parents=True)
    monkeypatch.setattr(_guides, "__file__", str(isolated / "_guides.py"))
    assert cli.main(["guide", "package"]) == 2
    assert "RECORD" in capsys.readouterr().err
    for payload, expected in (
        (None, False),
        ("{bad", False),
        ('{"dir_info":{"editable":true}}', True),
        ('{"dir_info":{"editable":false}}', False),
    ):
        dist = Mock()
        dist.read_text.return_value = payload
        assert _guides._is_editable(dist) is expected


def test_plugin_and_host_guides_cover_mcp_design_best_practices():
    """Shipped guides document narrow surface, 24 KB budget, TOON, deadlines and visibility."""
    plugin_doc = cli.guide("plugin")
    host_doc = cli.guide("host")
    for text in (plugin_doc, host_doc):
        assert "24 KB" in text
        assert "mcp_dispatch.toon" in text
        assert "drop the old spelling cleanly" in text
        assert "assert_host_contract" in text
        assert "check_skill_retrieval" in text
    assert "background" in plugin_doc.lower() and "paginate" in plugin_doc.lower()
    for shape in (
        '""',
        '"<pkg>/<action>"',
        '"<pkg>/<skill>"',
        '"<pkg>/skills/<skill>"',
        '"<pkg>/search"',
        '"<pkg>/"',
    ):
        assert shape in host_doc
    for topic in (
        "MountOptions",
        "deadline_s",
        "on_deadline",
        "mcp-dispatch[meaning]",
        "thread affinity",
    ):
        assert topic in host_doc
