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


def test_local_host_preserves_falsy_visible_and_rejects_awaitable_callbacks(dispatch):
    """local_host honors falsy callable visible and rejects awaitable authorize/run callbacks."""
    from mcp_dispatch._execution import execute

    class _FalsyDeny:
        def __bool__(self) -> bool:
            return False

        def __call__(self, tool: str, path: str) -> bool:
            return False

    falsy_host = local_host(lambda: nullcontext(None), visible=_FalsyDeny())
    (denied,) = dispatch.execute(GET, {"path": "note/get", "id": "1"}, host=falsy_host)
    assert denied.status == "refused" and denied.error == "NotFound"

    ran = []

    class _CustomAwaitable:
        def __await__(self):
            yield None

    async def async_auth(bound):
        ran.append("async_auth")

    for bad_auth in (async_auth, lambda b: _CustomAwaitable()):
        bad_host = local_host(lambda: nullcontext(None), authorize=bad_auth)
        (res,) = dispatch.execute(CREATE, write(1), host=bad_host)
        assert res.status == "refused" and res.error == "Unavailable"
    assert not ran

    bad_run_host = Host(
        lambda *_: True,
        lambda _: None,
        lambda _: _CustomAwaitable(),  # type: ignore[return-value]
    )
    (bad_run,) = execute(dispatch.registry, CREATE, write(1), host=bad_run_host)
    assert bad_run.status == "unknown"


def test_mixed_read_batch_bare_id_partial_refusal_foci_and_independent_help():
    """Mixed bare-id read batches refuse only bad items; hidden tools skip alias lookup; None id omitted from foci."""
    from mcp_dispatch import GET, Plugin, action
    from mcp_dispatch._batch import current_get
    from mcp_dispatch._execution import execute

    seen_foci: list[frozenset[str]] = []

    class Notes(Plugin):
        """Notes."""

        get_codes = ("nt",)

        @action(GET)
        def get(self, call, *, id: str | None = None) -> str:
            """Read a note."""
            scope = current_get()
            if scope is not None:
                seen_foci.append(scope.foci)
            return f"note:{id}"

    d = Dispatch(skill_search="words")
    d.add("note", Notes)
    alias_calls: list[str] = []

    def _record_alias(raw: str) -> str | None:
        alias_calls.append(raw)
        return None

    d.registry.resolve_alias = _record_alias

    host = local_host(lambda: nullcontext(None))
    rows = execute(d.registry, GET, {"id": ["nt1", "nope", "nt2"]}, host=host)
    assert [r.status for r in rows] == ["read", "refused", "read"]
    assert rows[0].payload == "note:nt1" and rows[2].payload == "note:nt2"

    rows2 = execute(
        d.registry, GET, {"calls": [{"id": "nt1"}, {"id": "nope"}]}, host=host
    )
    assert [r.status for r in rows2] == ["read", "refused"]

    # Hidden tool must not call resolve_alias.
    alias_calls.clear()
    hide_get = local_host(lambda: nullcontext(None), visible=lambda t, p: t != GET)
    (hidden_res,) = execute(d.registry, GET, {"id": "secret-alias"}, host=hide_get)
    assert hidden_res.status == "refused" and not alias_calls

    # Optional None id must not pollute current_get().foci with "None".
    seen_foci.clear()
    (none_res,) = execute(d.registry, GET, {"path": "note/get"}, host=host)
    assert none_res.status == "read" and seen_foci == [frozenset()]

    # write_batch="independent" updates scoped root help and tool description.
    (ind_help,) = execute(
        d.registry, GET, {"path": "?"}, host=host, write_batch="independent"
    )
    assert "Each runs on its own and all are answered together." in str(
        ind_help.payload
    )


def test_run_local_reraises_cancelled_error_and_invocation_freezes_defaults_and_extras(
    monkeypatch,
):
    """_run_local re-raises CancelledError; authorize and handler share copied defaults and model_extra."""
    import concurrent.futures
    import types

    from pydantic import BaseModel, ConfigDict

    from mcp_dispatch import GET, Plugin, action
    from mcp_dispatch._execution import _run_local

    # P0-A: concurrent.futures.CancelledError must not be converted to Outcome("unknown").
    class CancelMod(Plugin):
        """Cancel test."""

        @action(CREATE)
        def write_op(self, call) -> str:
            """Write."""
            raise concurrent.futures.CancelledError()

    d = Dispatch(skill_search="words")
    d.add("canc", CancelMod)
    bound_c = d.registry.resolve(CREATE, {"path": "canc/write_op"})
    assert isinstance(bound_c, Bound)
    with pytest.raises(concurrent.futures.CancelledError):
        _run_local(lambda: nullcontext(None), bound_c, writable=True)

    # P0-C: mutable default + monkeypatched default + nested BaseModel extra="allow".
    mod = types.ModuleType("_r2_mod")

    @action(GET)
    def mutate(call, *, items: list[str] = []) -> str:  # noqa: B006
        """Mutate default."""
        items.append("x")
        return ",".join(items)

    @action(GET)
    def mode_op(call, *, mode: str = "orig") -> str:
        """Mode."""
        return mode

    mutate.__module__ = mode_op.__module__ = mod.__name__
    mod.mutate = mutate  # type: ignore[attr-defined]
    mod.mode_op = mode_op  # type: ignore[attr-defined]

    class _Nested(BaseModel):
        model_config = ConfigDict(extra="allow")
        known: str

    class _Req(BaseModel):
        nested: _Nested

    class Defaults(Plugin):
        """Defaults and extras."""

        modules = (mod,)

        @action(GET)
        def typed_extra(self, call, request: _Req) -> str:
            """Typed with extra."""
            return str(request.nested.model_extra)

    d.add("defp", Defaults)
    seen_auth: list[tuple[dict[str, object], frozenset[str]]] = []
    host = local_host(
        lambda: nullcontext(None),
        authorize=lambda b: seen_auth.append((dict(b.params), b.supplied)),
    )

    (r1,) = d.execute(GET, {"path": "defp/mutate"}, host=host)
    (r2,) = d.execute(GET, {"path": "defp/mutate"}, host=host)
    assert r1.payload == "x" and r2.payload == "x"
    assert seen_auth == [({"items": ()}, frozenset()), ({"items": ()}, frozenset())]

    seen_auth.clear()
    monkeypatch.setattr(mod, "mode_op", lambda call, *, mode="patched": mode)
    (rm,) = d.execute(GET, {"path": "defp/mode_op"}, host=host)
    assert rm.payload == "patched"
    assert seen_auth == [({"mode": "patched"}, frozenset())]

    seen_auth.clear()
    (re_,) = d.execute(
        GET,
        {"path": "defp/typed_extra", "nested": {"known": "a", "secret": [1, 2]}},
        host=host,
    )
    assert re_.status == "read"
    assert seen_auth[0][0]["nested"]["secret"] == (1, 2)


def test_freeze_does_not_let_model_extra_shadow_aliased_declared_field():
    """model_extra must never overwrite an aliased declared field seen by authorize()."""
    from pydantic import BaseModel, ConfigDict, Field

    from mcp_dispatch import GET, Plugin, action

    class _Inner(BaseModel):
        model_config = ConfigDict(extra="allow")
        target: str = Field(alias="dest")

    class _Outer(BaseModel):
        inner: _Inner

    class AliasPkg(Plugin):
        """Aliased nested model."""

        @action(GET)
        def check(self, call, request: _Outer) -> str:
            """Check."""
            return request.inner.target

    d = Dispatch(skill_search="words")
    d.add("aliasp", AliasPkg)
    seen: list[object] = []
    host = local_host(
        lambda: nullcontext(None),
        authorize=lambda b: seen.append(b.params["inner"]["target"]),
    )
    (res,) = d.execute(
        GET,
        {"path": "aliasp/check", "inner": {"dest": "real", "target": "decoy"}},
        host=host,
    )
    assert res.status == "read" and res.payload == "real"
    assert seen == ["real"]
