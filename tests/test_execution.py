"""One scoped host sees the exact operations that are then executed."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import FrozenInstanceError, replace
from threading import Barrier

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    SEARCH,
    Bound,
    Dispatch,
    DispatchError,
    Host,
    Outcome,
    Plugin,
    Skill,
    Tool,
    action,
    searches,
)
from mcp_dispatch._execution import local_host
from mcp_dispatch._scope import scoped


class Notes(Plugin):
    """Public notes."""

    @action(GET)
    def read(self, call, *, key: str) -> str:
        """Read a note."""
        if key == "bad":
            raise DispatchError("Invalid", "Choose another key.")
        if key == "broken":
            raise RuntimeError("private trace")
        return key

    @action(CREATE)
    def write(self, call, *, data: dict[str, list[int]]) -> str:
        """Write a note."""
        call.append(data)
        return "ok"

    @searches(kinds=["note"])
    def find(self, call, *, q: str) -> str:
        """Find notes."""
        return "public"


class Private(Plugin):
    """Confidential entries."""

    @action(CREATE)
    def add(self, call) -> str:
        """Add a secret."""
        return "hidden"

    @searches(kinds=["secret"])
    def find(self, call, *, q: str) -> str:
        """Find secrets."""
        return "private"


@pytest.fixture
def dispatch():
    result = Dispatch(skill_search="words")
    result.add("note", Notes)
    result.add("vault", Private)
    return result


def write(n):
    return {"path": "note/write", "data": {"key": [n]}}


def local():
    return local_host(lambda: nullcontext(None))


@pytest.mark.parametrize(
    ("status", "options"),
    [
        ("missing", {}),
        ("read", {"receipt": "id"}),
        ("committed", {}),
        ("committed", {"receipt": " "}),
        ("read", {"error": "Conflict"}),
        ("refused", {"receipt": "id"}),
        ("failed", {"error": 1}),
        ("unknown", {}),
        ("unknown", {"retry": "fix"}),
        ("unstarted", {"retry": "replay"}),
    ],
)
def test_an_outcome_cannot_contradict_its_disposition(status, options):
    """A success has no error, and only a confirmed write has a receipt."""
    with pytest.raises(ValueError):
        Outcome(status, **options)


def test_preparation_owns_all_inputs_and_handlers_before_policy_runs(
    dispatch, monkeypatch
):
    """Mutating the caller's data or replacing a handler cannot change a prepared batch."""
    items = [write(1), write(2)]
    events: list[Bound] = []
    effects: list[object] = []
    plugin = dispatch.registry.package("note").plugin

    def authorize(bound):
        events.append(bound)
        items[1]["data"]["key"][0] = 900
        monkeypatch.setattr(plugin, "write", lambda *a, **k: "wrong")
        with pytest.raises(TypeError):
            bound.params["data"]["key"][0] = 88

    def run(bound):
        assert len(events) == 2 and bound is events[len(effects)]
        return Outcome("committed", bound.invoke(effects), receipt=f"R{len(effects)}")

    host = Host(lambda *_: True, authorize, run)
    with pytest.raises(FrozenInstanceError):
        setattr(host, "run", None)
    results = dispatch.execute(CREATE, {"calls": items}, host=host)
    assert [r.receipt for r in results] == ["R1", "R2"]
    assert effects == [{"key": [1]}, {"key": [2]}]


def test_all_bad_positions_are_located_and_help_is_still_a_read(dispatch):
    """Report every preflight refusal, cancel other writes and still return help."""

    def deny(bound):
        if bound.params["data"]["key"][0] == 2:
            raise DispatchError("Denied", "No write here.")

    host = Host(lambda *_: True, deny, lambda _: pytest.fail("A write started"))
    items = [write(1), write(2), {"path": "note/write"}, {"path": "note/write?"}]
    rows = dispatch.execute(CREATE, {"calls": items}, host=host)
    assert [r.status for r in rows] == ["unstarted", "refused", "refused", "read"]
    assert [r.error for r in rows][1:3] == ["Denied", "BadInput"]
    assert "Write a note" in rows[-1].payload


@pytest.mark.parametrize("bad", [None, [], {"calls": []}, {"calls": ["broken"]}])
def test_an_invalid_envelope_has_one_refusal(dispatch, bad):
    """Refuse the envelope once when it yields no usable sequence."""
    (row,) = dispatch.execute(CREATE, bad, host=local())
    assert row.status == "refused" and row.retry == "fix"


@pytest.mark.parametrize(
    "mode", ["revoked", "rollback", "lost", "wrong", "missing", "exception"]
)
def test_writes_stop_at_revocation_or_unconfirmed_completion(dispatch, mode):
    """Keep the first receipt and never start the third write after a runtime problem."""
    started = []
    authorized: list[object] = []

    def run(bound):
        assert len(authorized) == 3
        started.append(bound)
        if len(started) == 1:
            return Outcome("committed", "[error:Text] saved", receipt="first")
        if mode == "revoked":
            return Outcome("refused", error="Denied")
        if mode == "rollback":
            return Outcome("failed", error="Rollback")
        if mode == "lost":
            return Outcome("unknown", error="Lost", retry="replay")
        if mode == "wrong":
            return Outcome("read", "done")
        if mode == "exception":
            raise RuntimeError("private details")
        return None

    host = Host(lambda *_: True, authorized.append, run)
    first, second, third = dispatch.execute(
        CREATE, {"calls": [write(i) for i in range(3)]}, host=host
    )
    assert len(started) == 2 and first.receipt == "first"
    assert third.status == "unstarted"
    assert second.status == {"revoked": "refused", "rollback": "failed"}.get(
        mode, "unknown"
    )
    if second.status == "unknown":
        assert second.retry == ("replay" if mode == "lost" else "reconcile")
        assert "private details" not in second.payload


def test_independent_reads_continue_and_text_does_not_decide_status(dispatch):
    """One failed read does not stop another, even one returning error-looking text."""
    items = [
        {"path": "note/read", "key": k} for k in ("bad", "broken", "[error:Foo] saved")
    ]
    rows = dispatch.execute(GET, {"calls": items}, host=local())
    assert [r.status for r in rows] == ["refused", "failed", "read"]
    assert (
        "private trace" not in rows[1].payload
        and rows[2].payload == "[error:Foo] saved"
    )


@pytest.mark.parametrize(
    "exit_mode", ["normal", "raises", "denied", "suppressed", "setup"]
)
def test_the_local_adapter_only_confirms_a_write_after_a_clean_context_exit(
    dispatch, exit_mode
):
    """Distinguish a setup failure from a potentially committed write on context exit."""
    events: list[object] = []

    @contextmanager
    def make():
        if exit_mode == "setup":
            raise RuntimeError("could not connect")
        try:
            yield events if exit_mode != "suppressed" else None
        except AttributeError:
            assert exit_mode == "suppressed"
            return
        events.append("exit")
        if exit_mode == "raises":
            raise RuntimeError("lost")
        if exit_mode == "denied":
            raise DispatchError("Conflict", "did it commit?")

    (row,) = dispatch.execute(CREATE, write(2), host=local_host(make))
    if exit_mode == "normal":
        assert row.status == "committed" and row.receipt.startswith("local-")
        assert events == [{"key": [2]}, "exit"]
    else:
        assert row.status == ("failed" if exit_mode == "setup" else "unknown")
        assert row.receipt is None


def test_visibility_of_a_write_uses_its_owner_even_on_read_help(dispatch):
    """A read-tool request cannot disclose a hidden write or suggest its owner."""
    host = replace(
        local(), visible=lambda tool, path: (tool, path) != (CREATE, "note/write")
    )
    for path in ["note/?", "note/write?", "note/writ?"]:
        (row,) = dispatch.execute(GET, {"path": path}, host=host)
        assert "Write a note" not in row.payload
    (row,) = dispatch.execute(GET, {"path": "note/write"}, host=host)
    assert row.error == "NotFound" and "goes through" not in row.payload


def test_two_principals_never_share_name_lists_skills_or_search_targets(
    dispatch, tmp_path
):
    """Help, skill lists, hints and individual search results are scoped concurrently."""
    file = tmp_path / "private.md"
    file.write_text("---\ntitle: Secret\n---\nSecret details.", encoding="utf-8")

    def guide(name, owner, uses):
        return Skill(name, owner, "secret guide", "private procedure", (), uses, file)

    dispatch.registry.skills.update(
        {
            "hidden": guide("hidden", "vault", ()),
            "linked": guide("linked", "note", ("vault/add",)),
        }
    )
    barrier = Barrier(2)

    def ask(privileged):
        seen = []

        def visible(tool, path):
            return privileged or not path.startswith("vault/")

        host = replace(
            local(), visible=visible, authorize=lambda b: seen.append(b.action.package)
        )
        barrier.wait(timeout=5)
        help_, listing, detail, missing = dispatch.execute(
            GET,
            {
                "calls": [
                    {"path": "?"},
                    {"path": "skill/list"},
                    {"path": "skill/get", "name": "hidden"},
                    {"path": "vaut/add?"},
                ]
            },
            host=host,
        )
        (search,) = dispatch.execute(SEARCH, {"q": "secret guide"}, host=host)
        (skills,) = dispatch.execute(
            SEARCH, {"q": "secret guide", "t": "skill"}, host=host
        )
        assert ("vault" in help_.payload) == privileged
        assert ("vault" in missing.payload) == privileged
        assert ("hidden" in listing.payload) == privileged
        assert ("linked" in listing.payload) == privileged
        assert ("hidden" in skills.payload) == privileged
        assert (detail.status == "read") == privileged
        assert ("private" in search.payload) == privileged
        assert ("vault" in seen) == privileged and "note" in seen

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(ask, [False, True]))
    assert len(dispatch.registry.skills) == 2


def test_denial_of_a_second_search_provider_prevents_the_entire_search(dispatch):
    """Authorize every search target before invoking even the first provider."""
    seen = []

    def authorize(bound):
        seen.append(bound.action.package)
        if seen[-1] == "vault":
            raise DispatchError("Denied", "Narrow your search.")

    host = Host(lambda *_: True, authorize, lambda _: pytest.fail("started"))
    (row,) = dispatch.execute(SEARCH, {"q": "needle"}, host=host)
    assert row.status == "refused" and seen == ["note", "vault"]


def test_filtered_tools_and_descriptions_do_not_give_away_another_tool():
    """Remove denied tools and scrub visible metadata without modifying the source."""
    dispatch = Dispatch(
        [
            Tool(GET, "Read a note beside vault/add.", writes=False),
            Tool(CREATE, "Write"),
        ]
    )
    dispatch.add("vault", Private)
    host = replace(local(), visible=lambda tool, path: tool != CREATE)
    view = scoped(dispatch.registry, host.visible)
    assert CREATE not in view.tools and "vault" not in view.tools[GET].description
    assert "vault" in dispatch.registry.tools[GET].description
    (row,) = dispatch.execute(CREATE, {"path": "vault/add"}, host=host)
    assert row.error == "NotFound"


def test_policy_configuration_failure_is_fail_closed_for_the_whole_batch(dispatch):
    """Policy failures cannot grant access or reveal internal exception details."""

    def broken(*args):
        raise RuntimeError("sensitive info")

    for host in (replace(local(), visible=broken), replace(local(), authorize=broken)):
        rows = dispatch.execute(CREATE, {"calls": [write(1), write(2)]}, host=host)
        assert len(rows) == 2
        assert all(
            r.status == "refused" and "sensitive info" not in r.payload for r in rows
        )


def test_an_async_or_false_policy_cannot_accidentally_authorize_a_write(dispatch):
    """The synchronous contract must receive an actual authorization decision."""

    async def defer(bound):
        raise DispatchError("Denied", "Do not start this write.")

    for check in (defer, lambda _: False):
        host = Host(lambda *_: True, check, lambda _: pytest.fail("write started"))
        (result,) = dispatch.execute(CREATE, write(1), host=host)
        assert result.status == "refused"


def test_independent_write_batch_and_local_host_policies_and_outcome_content(
    dispatch,
):
    """Independent write batches continue past failures; local_host enforces writable and policies."""
    from mcp_dispatch._execution import execute

    calls = {"calls": [write(1), write(2), write(3)]}

    def run_item(bound):
        if bound.params["data"]["key"] == (2,):
            return Outcome("failed", error="Boom")
        return Outcome("committed", "ok", receipt="R", content=("img",))

    host = Host(lambda *_: True, lambda _: None, run_item)
    rows = execute(
        dispatch.registry, CREATE, calls, host=host, write_batch="independent"
    )
    assert [r.status for r in rows] == ["committed", "failed", "committed"]
    assert rows[0].content == ("img",)

    with pytest.raises(ValueError, match="invalid write_batch"):
        execute(dispatch.registry, CREATE, write(1), host=host, write_batch="bad")

    ro = local_host(lambda: nullcontext(None), writable=False)
    (refused_write,) = dispatch.execute(CREATE, write(1), host=ro)
    assert refused_write.status == "refused" and refused_write.error == "Forbidden"
