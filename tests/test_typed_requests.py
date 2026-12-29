"""A request model supplies the flat input contract for actions and searches."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import Any, ClassVar, Literal, Self

import pytest
from pydantic import BaseModel, Field, RootModel, model_validator

from mcp_dispatch import (
    CREATE,
    GET,
    Bound,
    DispatchError,
    Plugin,
    Registry,
    action,
    searches,
)
from mcp_dispatch.check import action_problems, integrity


class Edit(BaseModel):
    seen: ClassVar[list[Edit]] = []
    old: str = Field(min_length=1, description="Unique passage.", examples=["red"])
    new: str = Field(description="Replacement text.", examples=["blue", ""])
    rev: int | None = Field(None, ge=1, description="Revision.", examples=[2])
    mode: Literal["one", "all"] = Field("one", description="Matches to change.")

    @model_validator(mode="after")
    def different(self) -> Self:
        type(self).seen.append(self)
        if self.old == self.new:
            raise ValueError("Choose different text")
        return self


class Query(BaseModel):
    q: str = Field(description="Words to find.", examples=["sun"])
    t: str | None = Field(None, description="Kind.", examples=["note"])


class Notes(Plugin):
    """Edit and find notes."""

    @action(CREATE)
    def edit(self, call: list[Edit], request: Edit) -> str:
        """Replace one passage.

        Returns:
            The new text.

        Example:
            create {"path":"notes/edit","old":"red","new":"blue"}
        """
        call.append(request)
        return request.new

    @searches(kinds=["note"])
    def find(self, call: Any, request: Query) -> str:
        """Find a note.

        Returns:
            The query and its kind.

        Example:
            search {"t":"note","q":"sun"}
        """
        return f"{request.t} {request.q}"


@pytest.fixture
def notes() -> Registry:
    registry = Registry()
    registry.register("notes", Notes)
    Edit.seen.clear()
    return registry


def test_the_validated_request_reaches_the_handler_once(notes: Registry) -> None:
    """The host sees defaults and the original supplied names separately."""
    edits: list[Edit] = []
    first = notes.resolve(CREATE, {"path": "notes/edit", "old": "a", "new": ""})
    assert isinstance(first, Bound)
    assert first.supplied == {"old", "new"}
    assert first.params == {"old": "a", "new": "", "rev": None, "mode": "one"}
    assert len(Edit.seen) == 1
    assert first.invoke(edits) == ""
    assert len(Edit.seen) == 1 and edits[0] is Edit.seen[0]
    assert edits[0].model_fields_set == first.supplied
    second = notes.resolve(
        CREATE, {"path": "notes/edit", "old": "a", "new": "", "rev": None}
    )
    assert isinstance(second, Bound) and second.params == first.params
    assert second.supplied == {"old", "new", "rev"}
    assert second.run(edits) == ""
    assert edits[1].model_fields_set == second.supplied


def test_help_examples_and_checks_read_the_same_model(notes: Registry) -> None:
    """Each field has a flat path and its own constraints and examples."""
    assert "minLength 1" in notes.help("notes/edit/old")
    assert 'Unique passage. e.g. "red"' in notes.help("notes/edit")
    assert "at least 1 or null" in notes.help("notes/edit/rev")
    assert 'one of "one", "all"' in notes.help("notes/edit/mode")
    assert 'default "one"' in notes.help("notes/edit/mode")
    assert "required" in notes.help("notes/edit/new")
    assert "Replacement text." in notes.terminal_help("notes/edit/new", 90)
    assert "Words to find." in notes.help("search/q")
    assert not Edit.seen
    assert not integrity({"notes": Notes}, call=list)
    entry = notes.action("notes", "edit")
    doc = replace(entry.doc, example='create {"path":"notes/edit","old":"red"}')
    assert "new" in action_problems(notes, replace(entry, doc=doc))[0]


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ({"old": "x"}, "new"),
        ({"old": "x", "new": None}, "new"),
        ({"old": "", "new": "x"}, "old"),
        ({"old": "x", "new": "x"}, "Choose different text"),
        ({"old": "x", "new": "", "rev": 0}, "rev"),
        ({"old": "a", "new": "b", "extra": 1}, "unknown argument"),
        ({"request": {"old": "a", "new": "b"}}, "unknown argument"),
    ],
)
def test_invalid_requests_are_refused_at_binding(
    notes: Registry, args: dict[str, Any], reason: str
) -> None:
    """Whole-model rules and unexpected fields are checked before invocation."""
    with pytest.raises(DispatchError, match=reason) as caught:
        notes.resolve(CREATE, {"path": "notes/edit", **args})
    assert caught.value.code == "BadInput"
    assert caught.value.hint and "notes/edit?" in caught.value.hint


def test_typed_search_supports_the_kind_and_an_unqualified_query(
    notes: Registry,
) -> None:
    """The routing key is a field only for providers that accept it."""
    for args in ({"q": "sun", "t": "note"}, {"q": "sun"}):
        bound = notes.resolve("search", args)
        assert isinstance(bound, Bound)
        assert bound.supplied == args.keys()
        assert bound.invoke(None) == f"{args.get('t')} sun"


def test_replacing_scoped_help_retains_the_model(notes: Registry) -> None:
    """A visibility projection may change documentation without losing validation."""
    entry = notes.action("notes", "edit")
    params = tuple(replace(p, text="") for p in entry.params)
    scoped = replace(entry, doc=replace(entry.doc, body=""), params=params)
    bound = notes.bind(scoped, {"old": "a", "new": "b", "rev": "3"})
    assert bound.params["rev"] == 3
    assert bound.run([]) == "b"
    assert len(Edit.seen) == 1


def _plugin(function: Any) -> type[Plugin]:
    module = ModuleType("handlers")
    function.__name__ = "apply"
    function.__module__ = module.__name__
    vars(module)["apply"] = action(GET)(function)
    return type("Worker", (Plugin,), {"modules": (module,)})


def test_typed_module_functions_receive_the_host_context(notes: Registry) -> None:
    """A plain function has the same flat contract as a plugin method."""

    def handler(call: str, request: Edit) -> str:
        return call + request.new

    notes.register("worker", _plugin(handler))
    bound = notes.resolve(GET, {"path": "worker/apply", "old": "a", "new": "b"})
    assert isinstance(bound, Bound)
    assert bound.invoke("context: ") == "context: b"


class WithAlias(BaseModel):
    name: str = Field(alias="alternative")


class WithInputAlias(BaseModel):
    name: str = Field(validation_alias="alternative")


class Reserved(BaseModel):
    calls: int


class Empty(BaseModel):
    pass


class Dynamic(BaseModel):
    value: str = Field(default_factory=str)


class NotJSON(BaseModel):
    limit: float = float("inf")


@pytest.mark.parametrize(
    "model",
    [
        WithAlias,
        WithInputAlias,
        Reserved,
        Empty,
        BaseModel,
        RootModel[int],
        Dynamic,
        NotJSON,
        str,
        None,
    ],
)
def test_unsupported_request_declarations_fail_at_registration(model: object) -> None:
    """Unsupported models and defaults never publish a partial package."""

    def handler(call: Any, request: Any) -> str:
        return "unused"

    handler.__annotations__["request"] = model
    registry = Registry()
    with pytest.raises(TypeError, match="worker/apply"):
        registry.register("worker", _plugin(handler))
    assert "worker" not in registry.names()


def test_each_action_has_only_one_source_of_arguments() -> None:
    """Reject ambiguous injection, duplicate documentation and mixed declarations."""

    def mixed(call: Any, request: Edit, *, other: str) -> str:
        return other

    def multiple(call: Any, request: Edit, other: Query) -> str:
        return request.new

    def wrong(call: Any, data: Edit) -> str:
        return data.new

    def keyword(call: Any, *, request: Edit) -> str:
        return request.new

    def ambiguous(viewer: str, request: Edit) -> str:
        return viewer

    def repeated(call: Any, request: Edit) -> str:
        """Edit.

        Args:
            old: Other text.
        """
        return request.old

    for handler in (mixed, multiple, wrong, keyword, ambiguous, repeated):
        with pytest.raises(TypeError, match="worker/apply"):
            Registry().register("worker", _plugin(handler))


class Undescribed(BaseModel):
    value: int


def test_a_missing_description_is_reported_at_the_model_field() -> None:
    """A model owns its descriptions even if the handler has no Args section."""

    def handler(call: Any, request: Undescribed) -> str:
        return str(request.value)

    registry = Registry()
    registry.register("worker", _plugin(handler))
    problems = action_problems(registry, registry.action("worker", "apply"))
    assert any("field `value`" in issue and "model" in issue for issue in problems)


class Nested(BaseModel):
    ids: list[int]


class Bulk(BaseModel):
    changes: list[Nested] = Field(description="Sets of note IDs.")


def test_typed_authorization_freezes_nested_normalized_fields() -> None:
    """The original submission and nested policy views cannot affect execution."""

    def handler(call: Any, request: Bulk) -> str:
        return str(request.changes[0].ids)

    registry = Registry()
    registry.register("worker", _plugin(handler))
    ids = ["1"]
    bound = registry.resolve(GET, {"path": "worker/apply", "changes": [{"ids": ids}]})
    assert isinstance(bound, Bound)
    ids.append("2")
    with pytest.raises(TypeError):
        bound.params["changes"][0]["ids"] = ()
    assert bound.params["changes"][0]["ids"] == (1,)
    assert bound.invoke(None) == "[1]"


class _DemoColor(Enum):
    RED = "red"


class _DemoModel(BaseModel):
    items: list[str] = Field(description="Items")
    color: _DemoColor = Field(_DemoColor.RED, description="Color")
    when: date = Field(date(2026, 1, 2), description="Date")


class _BadPathModel(BaseModel):
    target: Path = Field(description="Target path")


def test_typed_request_lenient_json_enum_defaults_and_unfreezable_rejection():
    """TypedAction supports lenient JSON strings, Enum/date defaults, and rejects Path at register."""

    class Demo(Plugin):
        """Demo."""

        @action(CREATE)
        def typed(self, call: Any, request: _DemoModel) -> str:
            """Typed."""
            return f"{request.items}:{request.color.value}:{request.when}"

    class BadTyped(Plugin):
        """Bad typed."""

        @action(GET)
        def read(self, call: Any, request: _BadPathModel) -> str:
            """Read."""
            return str(request.target)

    class BadKw(Plugin):
        """Bad kw."""

        @action(GET)
        def read(self, call: Any, *, target: Path) -> str:
            """Read."""
            return str(target)

    reg = Registry(builtin_skills=False)
    reg.register("demo", Demo)
    bound = reg.resolve(CREATE, {"path": "demo/typed", "items": "['a', 'b']"})
    assert isinstance(bound, Bound)
    assert bound.params == {
        "items": ("a", "b"),
        "color": "red",
        "when": date(2026, 1, 2),
    }
    assert 'when="2026-01-02"' in bound.action.signature()
    assert bound.supplied == {"items"}
    assert bound.repairs == ("`items` (single quotes)",)
    assert bound.run(None) == "['a', 'b']:red:2026-01-02"

    for name, cls in (("bad1", BadTyped), ("bad2", BadKw)):
        with pytest.raises(TypeError, match="cannot be frozen"):
            reg.register(name, cls)


from collections.abc import Iterable as _Iterable
from typing import NotRequired as _NotRequired
from typing import Required as _Required
from typing import TypedDict as _TypedDict

type _TreeNode = list[_TreeNode]


class _Meta(_TypedDict):
    req: _Required[str]
    opt: _NotRequired[int]


def test_check_freezable_recursive_alias_typeddict_wrappers_and_unfreezable_iterable():
    """check_freezable handles recursive TypeAliasType and TypedDict wrappers, rejecting Iterable."""

    class Good(Plugin):
        """Recursive alias and TypedDict wrappers."""

        @action(GET)
        def walk(self, call: Any, *, tree: _TreeNode, meta: _Meta) -> str:
            """Walk."""
            return f"{len(tree)}:{meta['req']}"

    class BadIter(Plugin):
        """Unfreezable Iterable annotation."""

        @action(GET)
        def feed(self, call: Any, *, xs: _Iterable[int]) -> str:
            """Feed."""
            return str(list(xs))

    reg = Registry(builtin_skills=False)
    reg.register("good", Good)
    bound = reg.resolve(GET, {"path": "good/walk", "tree": [[]], "meta": {"req": "ok"}})
    assert isinstance(bound, Bound)
    assert bound.run(None) == "1:ok"

    with pytest.raises(TypeError, match="cannot be frozen"):
        reg.register("baditer", BadIter)


from collections import deque as _Deque
from typing import NewType as _NewType

import typing_extensions as _te

_WrappedIter = _NewType("_WrappedIter", _Deque[int])
type _AliasToNewTypeIter = _WrappedIter


class _ReadOnlyMeta(_TypedDict):
    tag: _te.ReadOnly[str]


def test_check_freezable_rejects_deque_and_nested_alias_newtype_and_accepts_te_readonly():
    """check_freezable rejects deque and TypeAlias->NewType->Iterable, and accepts typing_extensions.ReadOnly."""

    class OkRO(Plugin):
        """ReadOnly TypedDict."""

        @action(GET)
        def show(self, call: Any, *, meta: _ReadOnlyMeta) -> str:
            """Show."""
            return meta["tag"]

    class BadDeque(Plugin):
        """Unfreezable deque."""

        @action(GET)
        def feed(self, call: Any, *, xs: _Deque[int]) -> str:
            """Feed."""
            return str(list(xs))

    class BadAliasNewType(Plugin):
        """TypeAliasType wrapping NewType wrapping Iterable."""

        @action(GET)
        def feed(self, call: Any, *, xs: _AliasToNewTypeIter) -> str:
            """Feed."""
            return str(list(xs))

    reg = Registry(builtin_skills=False)
    reg.register("okro", OkRO)
    b = reg.resolve(GET, {"path": "okro/show", "meta": {"tag": "v1"}})
    assert isinstance(b, Bound) and b.run(None) == "v1"

    for name, cls in (("badd", BadDeque), ("badan", BadAliasNewType)):
        with pytest.raises(TypeError, match="cannot be frozen"):
            reg.register(name, cls)


class _BadTypedDict(_TypedDict):
    vals: _te.ReadOnly[_Deque[int]]


def test_check_freezable_validates_typeddict_fields_and_newtype_cycles():
    """TypedDict nested fields are checked before dict container shortcut; self-referential NewType terminates."""
    from mcp_dispatch._request import check_freezable

    class BadTDPlugin(Plugin):
        """TypedDict containing unfreezable deque."""

        @action(GET)
        def show(self, call: Any, *, meta: _BadTypedDict) -> str:
            """Show."""
            return str(meta)

    reg = Registry(builtin_skills=False)
    with pytest.raises(TypeError, match="cannot be frozen"):
        reg.register("badtd", BadTDPlugin)

    cyclic = _NewType("cyclic", int)
    setattr(cyclic, "__supertype__", cyclic)
    check_freezable("cyclic", cyclic)
