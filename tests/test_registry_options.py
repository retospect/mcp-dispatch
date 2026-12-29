"""Registry options retain their previous call syntax and types."""

import inspect
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from threading import Barrier, Event
from typing import Literal, get_type_hints

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    SEARCH,
    Dispatch,
    Host,
    Outcome,
    Plugin,
    Registry,
    RegistryOptions,
    action,
    searches,
)
from mcp_dispatch import registry as registry_module
from mcp_dispatch._execution import local_host
from mcp_dispatch.check import integrity
from tests.helpers import Point, shipping, write_skill


def test_registry_owns_the_defaults_for_every_forwarded_option():
    """The typed contract covers all and only the registry's named settings."""
    declared = get_type_hints(RegistryOptions)
    parameters = inspect.signature(Registry).parameters
    assert set(declared) == {
        key for key, p in parameters.items() if p.kind == p.KEYWORD_ONLY
    }
    assert RegistryOptions.__optional_keys__ == declared.keys()
    annotations = get_type_hints(Registry.__init__)
    assert declared == {key: annotations[key] for key in declared}
    assert Dispatch().registry.doc_limit == parameters["doc_limit"].default


def test_integrity_rejects_dispatch_only_settings_and_unknown_keys():
    """Registry forwarding cannot silently expand the test helper's accepted keywords."""
    for key in ("group", "initial_limit", "search", "skill_search", "extra"):
        with pytest.raises(TypeError, match=key):
            integrity({"demo": Plugin}, **{key: "unused"})
    with pytest.raises(TypeError, match="extra"):
        Dispatch(**dict(extra=42))


def test_unknown_keywords_are_rejected_before_inspecting_the_plugin_map():
    """Configuration mistakes get the original keyword diagnostic even with no plugins."""
    with pytest.raises(TypeError) as error:
        integrity({}, **dict(unsupported=True))
    assert (
        str(error.value)
        == "integrity() got an unexpected keyword argument 'unsupported'"
    )


def request(visible):
    return Host(
        visible, lambda _: None, lambda bound: Outcome("read", bound.invoke(None))
    )


def test_plugin_state_is_shared_but_the_registry_view_is_local_to_each_invocation():
    """Concurrent readers keep the same plugin and see only their own package list."""
    host = Dispatch(skill_search="words")
    other = Dispatch()
    gate = Barrier(2)

    class Reader(Plugin):
        @action(GET)
        def catalog(self, call):
            gate.wait(timeout=3)
            assert self is plugin and other.registry is other_plugin.registry
            assert self.registry.package("reader").plugin is self
            return ",".join(self.registry.names())

    host.add("reader", Reader)
    host.add("private", Reader)
    other.add("other", Reader)
    plugin = host.registry.package("reader").plugin
    other_plugin = other.registry.package("other").plugin

    def ask(privileged):
        policy = request(
            lambda tool, path: privileged or not path.startswith("private/")
        )
        (result,) = host.execute(GET, {"path": "reader/catalog"}, host=policy)
        assert result.status == "read" and plugin.registry is host.registry
        return result.payload

    with ThreadPoolExecutor(max_workers=2) as pool:
        limited, full = pool.map(ask, [False, True])
    assert limited == "reader,skill" and full == "private,reader,skill"


def test_an_inflight_entry_point_stays_discoverable_without_loading_its_siblings(
    monkeypatch,
):
    """The host name remains known between claiming an entry and registering it."""
    loading = Event()
    release = Event()

    class Notes(Plugin):
        @action(GET)
        def read(self, call):
            return "text"

    class Slow(Point):
        def load(self):
            loading.set()
            assert release.wait(timeout=3)
            return super().load()

    slow, other = Slow("slow", Notes), Point("other", Notes)
    monkeypatch.setattr(registry_module, "entry_points", lambda group: [slow, other])
    host = Dispatch()
    host.find_plugins()

    def read():
        return host.execute(GET, {"path": "slow/read"}, host=request(lambda *_: True))[
            0
        ].payload

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(read)
        assert loading.wait(timeout=3)
        try:
            assert "slow" in host.registry.names()
            second = pool.submit(read)
        finally:
            release.set()
        assert first.result() == second.result() == "text"
    assert (slow.loads, other.loads) == (1, 0)


@pytest.mark.parametrize("answer", [1, "yes", None])
def test_visibility_requires_an_explicit_true_at_discovery_and_resolution(answer):
    """A callback returning a truthy object cannot grant access."""

    class Notes(Plugin):
        @action(GET)
        def read(self, call):
            pytest.fail("hidden action ran")

    host = Dispatch()
    host.add("note", Notes)
    for denied in ("", "note/read"):
        policy = request(
            lambda tool, path, denied=denied: answer if path == denied else True
        )
        (result,) = host.execute(GET, {"path": "note/read"}, host=policy)
        assert result.status == "refused" and result.error == "NotFound"


def test_scoped_help_and_bad_arguments_hide_references_without_changing_validation():
    """Literal choices, defaults and diagnostic signatures use the same policy."""

    class Vault(Plugin):
        @action(CREATE)
        def add(self, call):
            pytest.fail("hidden write")

    class Public(Plugin):
        @action(GET)
        def describe(
            self, call, *, key: Literal["vault/add", "public/describe"] = "vault/add"
        ):
            return "default" if key == "vault/add" else "explicit"

    dispatch = Dispatch()
    dispatch.add("vault", Vault)
    dispatch.add("public", Public)
    policy = request(lambda tool, path: path != "vault/add")
    calls = [
        {"path": "public/describe?"},
        {"path": "public/describe/key?"},
        {"path": "public/describe/wrong?"},
        {"path": "public/describe", "key": "wrong"},
        {"path": "public/describe"},
        {"path": "public/describe", "key": "public/describe"},
    ]
    rows = dispatch.execute(GET, {"calls": calls}, host=policy)
    assert [r.status for r in rows] == [
        "read",
        "read",
        "refused",
        "refused",
        "read",
        "read",
    ]
    assert all("vault/add" not in str(r.payload) for r in rows)
    assert rows[-2].payload == "default" and rows[-1].payload == "explicit"
    assert "vault/add" in dispatch.registry.help("public/describe")


def test_hidden_search_is_absent_from_root_help_and_wrong_tool_suggestions():
    """The help page and repair hint cannot advertise a denied tool."""
    dispatch = Dispatch()
    policy = request(lambda tool, path: tool != SEARCH)
    listing, bad = dispatch.execute(
        GET, {"calls": [{"path": "?"}, {"path": "search"}]}, host=policy
    )
    assert listing.status == "read" and "search" not in str(listing.payload)
    assert bad.status == "refused" and "send search" not in str(bad.payload)


@pytest.mark.parametrize(
    "body",
    [
        "Remember vault/add after reading.",
        'search {"t":"private","q":"example"}',
        'get {"path":"skill/get","name":"private-guide"}',
    ],
)
def test_the_guide_reader_filters_current_prose_searches_and_skill_links(
    tmp_path, body
):
    """A later change to guide text cannot escape the request's visibility policy."""

    class Vault(Plugin):
        @action(CREATE)
        def add(self, call):
            pytest.fail("example ran")

        @searches(kinds=["private"])
        def find(self, call, *, q: str):
            pytest.fail("search ran")

    dispatch = Dispatch(skill_search="words")
    write_skill(tmp_path, "open")
    write_skill(tmp_path, "linked", body=body)
    write_skill(tmp_path, "private-guide")
    dispatch.add("vault", Vault)
    dispatch.add("notes", shipping(Plugin, tmp_path))
    full = local_host(lambda: nullcontext(None))
    limited = replace(
        full,
        visible=lambda tool, path: (
            not path.startswith("vault/") and path != "notes/private-guide"
        ),
    )
    (listing,) = dispatch.execute(GET, {"path": "skill/list"}, host=limited)
    assert listing.status == "read" and "open" in str(listing.payload)
    assert "linked" not in str(listing.payload)
    (all_guides,) = dispatch.execute(GET, {"path": "skill/list"}, host=full)
    assert "linked" in str(all_guides.payload)
    args = {"path": "skill/get", "name": "open"}
    (first,) = dispatch.execute(GET, args, host=limited)
    assert first.status == "read"
    write_skill(tmp_path, "open", body=body)
    (hidden,) = dispatch.execute(GET, args, host=limited)
    assert hidden.status == "refused" and hidden.error == "NotFound"
    assert body not in str(hidden.payload)
    (shown,) = dispatch.execute(GET, args, host=full)
    assert shown.status == "read" and shown.payload == body


def test_a_denied_skill_list_cannot_appear_in_a_lookup_or_search_hint(tmp_path):
    """The guide search and individual reader remain usable without listing."""
    write_skill(tmp_path, "open")
    dispatch = Dispatch(skill_search="words")
    dispatch.add("notes", shipping(Plugin, tmp_path))
    policy = replace(
        local_host(lambda: nullcontext(None)),
        visible=lambda tool, path: path != "skill/list",
    )
    (unknown,) = dispatch.execute(
        GET, {"path": "skill/get", "name": "absent"}, host=policy
    )
    (empty,) = dispatch.execute(SEARCH, {"q": "unrelated", "t": "skill"}, host=policy)
    assert unknown.status == "refused" and "skill/list" not in str(unknown.payload)
    assert empty.status == "read" and empty.payload == "No skill matches."


def test_scope_preserves_package_file_paths_and_prose_while_enforcing_file_visibility(
    tmp_path,
):
    """Non-action slash paths stay visible, while hidden package files are withheld."""
    from mcp_dispatch import PackageFiles, package_file_plugin

    files = tmp_path / "files"
    (files / "templates").mkdir(parents=True)
    (files / "templates" / "calendar.json").write_text('{"ok": true}', encoding="utf-8")
    body = 'Read it: get {"path": "package-file/get", "id": "almanac/templates/calendar.json"}'
    write_skill(tmp_path, "use-template", body=body)

    class Almanac(Plugin):
        """Almanac package."""

        package_files = PackageFiles(files, indexed=("templates/",))

        @classmethod
        def skills_dir(cls):
            return tmp_path

        @action(GET)
        def show(self, call):
            """Show almanac/templates/calendar.json and read/write status."""
            return "ok"

    class Read(Plugin):
        """Read helper."""

        @action(GET)
        def ping(self, call):
            """Ping."""
            return "pong"

    dispatch = Dispatch(skill_search="words")
    dispatch.add("almanac", Almanac)
    dispatch.add("read", Read)
    dispatch.add("package-file", package_file_plugin(dispatch.registry.read_tool))

    allow_all = local_host(lambda: nullcontext(None))
    (listing,) = dispatch.execute(GET, {"path": "skill/list"}, host=allow_all)
    assert "use-template" in str(listing.payload)
    (doc,) = dispatch.execute(GET, {"path": "almanac/show?"}, host=allow_all)
    assert "almanac/templates/calendar.json" in str(doc.payload)
    assert "read/write" in str(doc.payload)
    (guide,) = dispatch.execute(
        GET, {"path": "skill/get", "name": "use-template"}, host=allow_all
    )
    assert guide.status == "read" and "calendar.json" in str(guide.payload)

    hide_file = local_host(
        lambda: nullcontext(None),
        visible=lambda t, p: p != "almanac/files/templates/calendar.json",
    )
    (denied,) = dispatch.execute(
        GET, {"path": "skill/get", "name": "use-template"}, host=hide_file
    )
    assert denied.status == "refused" and denied.error == "NotFound"


def test_skill_name_colliding_with_action_requires_skills_namespace_visibility(
    tmp_path,
):
    """Allowing an action does not accidentally expose a same-named skill."""
    write_skill(tmp_path, "show", body="Guide for show.")

    class Notes(Plugin):
        """Notes."""

        @classmethod
        def skills_dir(cls):
            return tmp_path

        @action(GET)
        def show(self, call):
            """Show a note."""
            return "note"

    dispatch = Dispatch(skill_search="words")
    dispatch.add("notes", Notes)
    allow_action_only = local_host(
        lambda: nullcontext(None),
        visible=lambda t, p: p in ("", "notes/show", "skill/list", "skill/get"),
    )
    (listing,) = dispatch.execute(GET, {"path": "skill/list"}, host=allow_action_only)
    assert "show (" not in str(listing.payload)

    allow_both = local_host(
        lambda: nullcontext(None),
        visible=lambda t, p: (
            p in ("", "notes/show", "notes/skills/show", "skill/list", "skill/get")
        ),
    )
    (listing2,) = dispatch.execute(GET, {"path": "skill/list"}, host=allow_both)
    assert "show (notes)" in str(listing2.payload)


def test_scope_hides_skill_referencing_wildcard_kind_when_wildcard_searcher_is_hidden(
    tmp_path,
):
    """A guide searching an undeclared kind is hidden if the wildcard searcher is denied."""
    write_skill(tmp_path, "find-any", body='search {"q": "hello", "t": "custom"}')

    class Wild(Plugin):
        """Wildcard searcher."""

        @classmethod
        def skills_dir(cls):
            return tmp_path

        @searches()
        def find(self, call, *, q: str):
            """Search anything."""
            return q

    dispatch = Dispatch(skill_search="words")
    dispatch.add("wild", Wild)
    hide_wild = local_host(
        lambda: nullcontext(None),
        visible=lambda t, p: p != "wild/search",
    )
    (listing,) = dispatch.execute(GET, {"path": "skill/list"}, host=hide_wild)
    assert "find-any" not in str(listing.payload)


def test_scope_overlapping_prefix_hidden_default_and_batched_file_guide(tmp_path):
    """Hidden longer prefix refuses rather than falling back; hidden defaults keep real value for policy; batched file guides checked."""
    from mcp_dispatch import PackageFiles, package_file_plugin
    from mcp_dispatch._scope import scoped

    files_dir = tmp_path / "pkgfiles"
    files_dir.mkdir()
    (files_dir / "secret.txt").write_text("top-secret", encoding="utf-8")
    skills_dir = tmp_path / "skills"
    write_skill(
        skills_dir,
        "batched-secret",
        body='get {"calls": [{"path": " package-file/get ", "id": "almanac/secret.txt"}]}',
    )

    class XShort(Plugin):
        """Short prefix."""

        get_codes = ("x",)

        @action(GET)
        def get(self, call, *, id: str) -> str:
            """Read short."""
            return f"short:{id}"

    class XLong(Plugin):
        """Longer overlapping prefix."""

        get_codes = ("x1",)

        @action(GET)
        def get(self, call, *, id: str) -> str:
            """Read long."""
            return f"long:{id}"

    class Vault(Plugin):
        """Secret vault."""

        @action(CREATE)
        def add(self, call, *, v: str = "a") -> str:
            """Add."""
            return v

    class Almanac(Plugin):
        """Almanac with default mentioning hidden action and batched file guide."""

        package_files = PackageFiles(files_dir)

        @classmethod
        def skills_dir(cls):
            return skills_dir

        @action(GET)
        def show(self, call, *, target: str = "vault/add") -> str:
            """Show."""
            return target

    d = Dispatch(skill_search="words")
    d.add("xshort", XShort)
    d.add("xlong", XLong)
    d.add("vault", Vault)
    d.add("almanac", Almanac)
    d.add("package-file", package_file_plugin(GET))

    vis = lambda t, p: (  # noqa: E731
        not p.startswith("xlong/")
        and not p.startswith("vault/")
        and p != "almanac/files/secret.txt"
    )
    view = scoped(d.registry, vis)

    # P1.7: x12 matches canonical x1 (hidden) -> refuses instead of routing to xshort.
    seen_auth: list[dict[str, object]] = []
    host = local_host(
        lambda: nullcontext(None),
        visible=vis,
        authorize=lambda b: seen_auth.append(dict(b.params)),
    )
    (refused_x12,) = d.execute(GET, {"id": "x12"}, host=host)
    assert refused_x12.status == "refused"
    (ok_x2,) = d.execute(GET, {"id": "x2"}, host=host)
    assert ok_x2.status == "read" and ok_x2.payload == "short:x2"

    # P1.9: help hides default, authorize sees real effective default "vault/add".
    assert "<hidden>" in view.help("almanac/show")
    assert "vault/add" not in view.help("almanac/show")
    seen_auth.clear()
    (shown,) = d.execute(GET, {"path": "almanac/show"}, host=host)
    assert shown.status == "read" and seen_auth == [{"target": "vault/add"}]

    # P1.10: batched package-file/get with whitespace path hides guide when file denied.
    (guide_res,) = d.execute(
        GET, {"path": "skill/get", "name": "batched-secret"}, host=host
    )
    assert guide_res.status == "refused"


def test_scope_reference_search_action_hidden_package_and_availability():
    """Scope checks both @action search and @searches, hides fully hidden packages, and scrubs availability."""
    from mcp_dispatch._scope import scoped

    class Secret(Plugin):
        """Secret package."""

        @action(GET)
        def search(self, call, *, q: str = "") -> str:
            """Action literally named search."""
            return q

    class Visible(Plugin):
        """Visible package mentioning secret/search and secret/files."""

        @action(GET)
        def info(self, call) -> str:
            """See secret/search for details."""
            return "ok"

        @action(GET)
        def files_note(self, call) -> str:
            """See secret/files for artifacts."""
            return "ok"

    d = Dispatch(skill_search="words")
    d.add("secret", Secret)
    d.add("vis", Visible)
    d.registry.availability = lambda: {
        "secret": "down",
        "vis": "depends on secret/search",
    }

    view = scoped(d.registry, lambda t, p: not p.startswith("secret/"))
    assert "secret/search" not in view.help("vis/info")
    assert "secret/files" not in view.help("vis/files_note")
    root = view.help("")
    assert "secret" not in root
    assert "depends on" not in root


def test_alias_dispatch_error_scoped_direct_route_and_p1f_reference_filtering(tmp_path):
    """Alias DispatchError is per-item; hidden read_tool skips alias on direct batch/resolve; P1-F filters cleanly."""
    from mcp_dispatch import PackageFiles, package_file_plugin
    from mcp_dispatch._scope import scoped
    from mcp_dispatch.errors import DispatchError

    # P1-E: alias DispatchError per-position + direct view.batch/resolve skips resolve_alias.
    class Notes(Plugin):
        """Notes."""

        get_codes = ("nt",)

        @action(GET)
        def get(self, call, *, id: str) -> str:
            """Read note."""
            return f"n:{id}"

    d = Dispatch(skill_search="words")
    d.add("note", Notes)
    alias_hits: list[str] = []

    def _alias(raw: str) -> str | None:
        alias_hits.append(raw)
        if raw == "bad-alias":
            raise DispatchError("BadInput", "malformed alias")
        return None

    d.registry.resolve_alias = _alias
    host = local_host(lambda: nullcontext(None))
    rows = d.execute(GET, {"id": ["nt1", "bad-alias", "nt2"]}, host=host)
    assert [r.status for r in rows] == ["read", "refused", "read"]
    assert rows[0].payload == "n:nt1" and rows[2].payload == "n:nt2"

    alias_hits.clear()
    hide_get = scoped(d.registry, lambda t, p: t != GET)
    with pytest.raises(DispatchError):
        hide_get.batch({"id": "secret-alias"}, GET)
    with pytest.raises(DispatchError):
        hide_get.resolve(GET, {"id": "secret-alias"})
    assert alias_hits == []

    # P1-F: secret/? in availability, padded skill/get, double-space file call, file-only package.
    fdir = tmp_path / "assets_files"
    fdir.mkdir()
    (fdir / "pub.txt").write_text("public", encoding="utf-8")
    (fdir / "sec.txt").write_text("secret", encoding="utf-8")
    sdir = tmp_path / "skills_p1f"
    write_skill(sdir, "hidden-target", body='get {"path": "note/get", "id": "nt1"}')
    write_skill(
        sdir,
        "padded-skill-ref",
        body='get {"path": " skill/get ", "name": "hidden-target"}',
    )
    write_skill(
        sdir,
        "double-space-file",
        body='get  {"calls": [{"path": "package-file/get", "id": "assets/sec.txt"}]}',
    )
    write_skill(
        sdir,
        "file-only-guide",
        body='get {"path": "package-file/get", "id": "assets/pub.txt"}\nSee assets/files.',
    )

    class Secret(Plugin):
        """Secret."""

        @action(GET)
        def get(self, call) -> str:
            """Secret get."""
            return "s"

    class Assets(Plugin):
        """File-only package with zero actions or searchers."""

        package_files = PackageFiles(fdir)

        @classmethod
        def skills_dir(cls):
            return sdir

    d2 = Dispatch(skill_search="words")
    d2.add("note", Notes)
    d2.add("secret", Secret)
    d2.add("assets", Assets)
    d2.add("package-file", package_file_plugin(GET))
    d2.registry.availability = lambda: {"note": "See secret/? for outage details."}

    # Allow-all: file-only package guide is visible and readable.
    allow_all = local_host(lambda: nullcontext(None))
    (ok_guide,) = d2.execute(
        GET, {"path": "skill/get", "name": "file-only-guide"}, host=allow_all
    )
    assert ok_guide.status == "read" and "assets/pub.txt" in str(ok_guide.payload)

    # Scoped: secret/? scrubbed, padded skill/get hidden, double-space denied file rejected.
    vis = lambda t, p: (  # noqa: E731
        not p.startswith("secret/")
        and p != "assets/hidden-target"
        and p != "assets/files/sec.txt"
    )
    view2 = scoped(d2.registry, vis)
    assert "secret/?" not in view2.help("")
    assert "padded-skill-ref" not in view2.skills

    sc_host = local_host(lambda: nullcontext(None), visible=vis)
    (ref_pad,) = d2.execute(
        GET, {"path": "skill/get", "name": "padded-skill-ref"}, host=sc_host
    )
    assert ref_pad.status == "refused"
    (ref_dbl,) = d2.execute(
        GET, {"path": "skill/get", "name": "double-space-file"}, host=sc_host
    )
    assert ref_dbl.status == "refused"


def test_scope_body_preserves_json_string_spaces_and_skill_searcher_requirement(
    tmp_path,
):
    """_body keeps double spaces inside JSON string values; host-owned skill needs a searcher and scrubs t=skill."""
    from mcp_dispatch import PackageFiles, package_file_plugin
    from mcp_dispatch._scope import scoped

    fdir = tmp_path / "spaced_files"
    fdir.mkdir()
    fname = "note get  {x}.txt"
    (fdir / fname).write_text("ok", encoding="utf-8")
    sdir = tmp_path / "spaced_skills"
    write_skill(
        sdir,
        "spaced-file-guide",
        body=f'get {{"path": "package-file/get", "id": "demo/{fname}"}}',
    )

    class Demo(Plugin):
        """Demo with spaced filename."""

        package_files = PackageFiles(fdir)

        @classmethod
        def skills_dir(cls):
            return sdir

    d = Dispatch(skill_search="words")
    d.add("demo", Demo)
    d.add("package-file", package_file_plugin(GET))
    allow_exact = local_host(
        lambda: nullcontext(None),
        visible=lambda t, p: (
            not p.startswith("demo/files/") or p == f"demo/files/{fname}"
        ),
    )
    (ok_g,) = d.execute(
        GET, {"path": "skill/get", "name": "spaced-file-guide"}, host=allow_exact
    )
    assert ok_g.status == "read"

    # Host-owned skill package with ONLY skill/get (no searcher) => suggest_skills False & t=skill scrubbed.
    class HostSkillNoSearch(Plugin):
        """Host skill without search."""

        @action(GET)
        def get(self, call, *, name: str) -> str:
            """Get skill."""
            return name

    d2 = Dispatch(
        builtin_skills=False,
        search="Find items or use t=skill for guides.",
        skill_search="words",
    )
    d2.add("skill", HostSkillNoSearch)
    view_no_search = scoped(d2.registry, lambda t, p: True)
    assert view_no_search.suggest_skills is False
    assert "t=skill" not in view_no_search.tools["search"].description

    # Host-owned skill package WITH searcher => suggest_skills True when visible, t=skill scrubbed when hidden.
    class HostSkillWithSearch(Plugin):
        """Host skill with search."""

        @action(GET)
        def get(self, call, *, name: str) -> str:
            """Get skill."""
            return name

        @searches(kinds=["skill"])
        def find(self, call, *, q: str) -> str:
            """Search skills."""
            return q

    d3 = Dispatch(
        builtin_skills=False,
        search="Find items or use t=skill for guides.",
        skill_search="words",
    )
    d3.add("skill", HostSkillWithSearch)
    view_ok = scoped(d3.registry, lambda t, p: True)
    assert view_ok.suggest_skills is True
    assert "t=skill" in view_ok.tools["search"].description
    view_hidden = scoped(d3.registry, lambda t, p: p != "skill/search")
    assert view_hidden.suggest_skills is False
    assert "t=skill" not in view_hidden.tools["search"].description
