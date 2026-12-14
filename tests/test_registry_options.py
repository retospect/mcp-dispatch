"""Registry options retain their previous call syntax and types."""

import inspect
from typing import get_type_hints

import pytest

from mcp_dispatch import Dispatch, Plugin, Registry, RegistryOptions
from mcp_dispatch.check import integrity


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
