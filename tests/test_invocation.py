"""Authorization and execution share one captured operation."""

from types import MappingProxyType
from typing import Any

import pytest

from mcp_dispatch import CREATE, Bound, Plugin, Registry, Tool, action, searches


def test_a_write_keeps_its_tool_and_private_copy_of_nested_arguments() -> None:
    """Neither the input owner nor the policy view can revise the prepared edit."""

    class Writer(Plugin):
        @action(CREATE)
        def record(self, call: Any, *, rows: list[dict[str, list[int]]]) -> object:
            rows[0]["ids"].append(call)
            return rows

    registry = Registry()
    registry.register("notes", Writer)
    rows = [{"ids": [1]}]
    bound = registry.resolve(CREATE, {"path": "notes/record", "rows": rows})
    assert isinstance(bound, Bound)
    rows[0]["ids"].append(2)
    registry.tools[CREATE] = Tool(CREATE, "Changed", writes=False)
    assert bound.tool.writes
    assert bound.supplied == {"rows"}
    assert isinstance(bound.params, MappingProxyType)
    assert isinstance(bound.params["rows"], tuple)
    with pytest.raises(TypeError):
        bound.params["rows"][0]["ids"] = ()
    assert bound.params["rows"][0]["ids"] == (1,)
    assert bound.invoke(3) == [{"ids": [1, 3]}]
    assert bound.invoke(4) == [{"ids": [1, 4]}]
    assert bound.params["rows"][0]["ids"] == (1,)


def test_multiple_searches_keep_every_captured_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A later method replacement affects only a new search."""

    class Provider(Plugin):
        @searches()
        def find(self, call: Any, *, q: str) -> str:
            return f"{q} by {call}"

    registry = Registry()
    registry.register("first", Provider)
    registry.register("second", Provider)
    bound = registry.resolve("search", {"q": "one"})
    assert isinstance(bound, Bound)
    assert [other.action.package for other in bound.others] == ["second"]
    monkeypatch.setattr(Provider, "find", lambda self, call, *, q: "changed")
    assert bound.invoke("me") == "[first]\none by me\n\n[second]\none by me"
    fresh = registry.resolve("search", {"q": "one"})
    assert isinstance(fresh, Bound)
    assert fresh.run("me") == "[first]\nchanged\n\n[second]\nchanged"
