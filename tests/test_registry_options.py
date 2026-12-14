"""Registry options retain their previous call syntax and types."""

import inspect
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event
from typing import get_type_hints

import pytest

from mcp_dispatch import (
    GET,
    Dispatch,
    Host,
    Outcome,
    Plugin,
    Registry,
    RegistryOptions,
    action,
)
from mcp_dispatch import registry as registry_module
from mcp_dispatch.check import integrity
from tests.helpers import Point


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
