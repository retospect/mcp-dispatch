"""An action that is a plain function of a module: the function a test calls
is the function the dispatcher runs."""

from __future__ import annotations

import types

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    Bound,
    DispatchError,
    Help,
    Plugin,
    Registry,
    action,
)
from mcp_dispatch.check import action_problems
from tests import shelf_functions
from tests.shelf_functions import Call, lend, who_has


class Shelf(Plugin):
    """Books on a shelf: what is there and who has borrowed one."""

    modules = (shelf_functions,)


@pytest.fixture
def registry() -> Registry:
    found = Registry(skills_from="files")
    found.register("shelf", Shelf)
    return found


def test_the_tagged_functions_a_module_defines_are_the_actions(registry):
    package = registry.packages["shelf"]
    assert sorted(package.actions) == ["lend", "who_has"]
    assert package.search is not None and package.search.name == "find"
    assert package.search.kinds == ("book",)
    # what the module imports, and what it does not tag, is not published
    assert {"parse", "helper", "Call"}.isdisjoint(package.actions)


def test_the_action_is_the_function_itself_not_a_wrapper(registry):
    assert registry.action("shelf", "lend").fn is lend
    assert registry.action("shelf", "who_has").fn is who_has


def test_a_direct_call_and_a_call_through_the_dispatcher_give_the_same(registry):
    arguments = {"book": "b12", "to": "mira"}
    found = registry.resolve("create", {"path": "shelf/lend", **arguments})
    assert isinstance(found, Bound)
    through = found.run(Call("ada"))
    assert through == lend(Call("ada"), **arguments)
    assert through == "mira has b12 (home), recorded by ada"


def test_what_the_host_hands_to_a_call_is_the_first_argument(registry):
    call = Call("ada")
    found = registry.resolve(
        "create", {"path": "shelf/lend", "book": "b12", "to": "mira"}
    )
    assert isinstance(found, Bound)
    found.run(call)
    asked = registry.resolve("get", {"path": "shelf/who_has", "book": "b12"})
    assert isinstance(asked, Bound) and asked.run(call) == "mira"


def test_the_type_hints_of_a_function_are_checked_as_those_of_a_method(
    registry: Registry,
) -> None:
    with pytest.raises(DispatchError) as refused:
        registry.resolve(
            "create",
            {"path": "shelf/lend", "book": "b12", "to": "mira", "how": "car"},
        )
    assert "`how`" in refused.value.message
    with pytest.raises(DispatchError) as missing:
        registry.resolve("create", {"path": "shelf/lend", "book": "b12"})
    assert "`to` is missing" in missing.value.message
    # the function itself checks nothing: in a direct call that is left to a
    # type checker (this suite switches `arg-type` off for its tests)
    said = lend(Call("ada"), book="b", to="m", how="car")
    assert "(car)" in said


def test_a_refusal_of_a_function_reaches_the_caller(registry):
    found = registry.resolve(
        "create", {"path": "shelf/lend", "book": "missing", "to": "mira"}
    )
    assert isinstance(found, Bound)
    with pytest.raises(DispatchError) as refused:
        found.run(Call("ada"))
    assert refused.value.code == "NotFound"


def test_help_is_made_from_the_signature_and_docstring_of_the_function(registry):
    found = registry.resolve("create", {"path": "shelf/lend?"})
    assert isinstance(found, Help)
    assert found.text.startswith(
        "shelf/lend (tool: create): Record that someone has borrowed a book."
    )
    assert '- how (one of "home", "desk"; default "home"): Where it goes.' in found.text
    listed = registry.resolve("get", {"path": "shelf/?"})
    assert isinstance(listed, Help)
    assert "- shelf/lend: Record that someone has borrowed a book." in listed.text
    assert "found through the `search` tool: book" in listed.text


def test_a_search_goes_to_the_function_that_is_tagged_for_its_kind(registry):
    call = Call("ada", {"b12": "mira", "b13": "ben"})
    found = registry.resolve("search", {"q": "mira", "t": "book"})
    assert isinstance(found, Bound) and found.run(call) == "b12"


def test_the_check_finds_nothing_wrong_with_a_documented_function(registry):
    for name in ("lend", "who_has"):
        assert action_problems(registry, registry.action("shelf", name)) == []
    search = registry.packages["shelf"].search
    assert search is not None and action_problems(registry, search) == []


def test_methods_and_functions_can_stand_in_one_package():
    class Both(Plugin):
        """Books, and one action of the class itself."""

        modules = (shelf_functions,)

        @action(GET)
        def count(self, call: Call) -> str:
            """Say how many books are out.

            Returns:
                The number.

            Example:
                get {"path": "both/count"}
            """
            return str(len(call.books))

    registry = Registry(skills_from="files")
    registry.register("both", Both)
    assert sorted(registry.packages["both"].actions) == ["count", "lend", "who_has"]
    found = registry.resolve("get", {"path": "both/count"})
    assert isinstance(found, Bound) and found.run(Call("ada", {"b1": "m"})) == "1"


def _module(name: str, **members: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for attr, member in members.items():
        if isinstance(member, types.FunctionType):
            member.__module__ = name
        setattr(module, attr, member)
    return module


def _tagged(name: str = "add"):
    @action(CREATE)
    def fn(call: object, *, title: str) -> str:
        """Add a book."""
        return title

    fn.__name__ = name
    return fn


def test_a_function_a_module_only_imports_is_not_its_action():
    theirs = _tagged()
    _module("theirs", add=theirs)
    ours = types.ModuleType("ours")
    ours.add = theirs  # type: ignore[attr-defined]

    class Ours(Plugin):
        """Imports a tagged function and defines none."""

        modules = (ours,)

    registry = Registry(skills_from="files")
    registry.register("ours", Ours)
    assert registry.packages["ours"].actions == {}


def test_a_function_with_a_second_name_stops_the_start():
    add = _tagged()
    module = _module("twice", add=add, also=add)

    class Twice(Plugin):
        """One function under two names."""

        modules = (module,)

    with pytest.raises(TypeError, match="has a second name, 'also'"):
        Registry(skills_from="files").register("twice", Twice)


def test_a_name_that_two_modules_define_stops_the_start():
    first = _module("first", add=_tagged())
    second = _module("second", add=_tagged())

    class Two(Plugin):
        """Two modules that both define add."""

        modules = (first, second)

    with pytest.raises(TypeError, match="two/add is defined twice: second has it"):
        Registry(skills_from="files").register("two", Two)


def test_a_name_of_the_class_and_of_a_module_stops_the_start():
    module = _module("clash", add=_tagged())

    class Clash(Plugin):
        """A method and a function of one name."""

        modules = (module,)

        @action(CREATE)
        def add(self, call: object, *, title: str) -> str:
            """Add a book."""
            return title

    with pytest.raises(TypeError, match="clash/add is defined twice"):
        Registry(skills_from="files").register("clash", Clash)


def test_what_modules_lists_must_be_modules():
    class Wrong(Plugin):
        """Names a function where a module is due."""

        modules = (lend,)  # type: ignore[assignment]

    with pytest.raises(TypeError, match="`modules` lists modules"):
        Registry(skills_from="files").register("wrong", Wrong)


def test_a_function_without_a_call_context_stops_the_start():
    @action(GET)
    def nothing() -> str:
        """Takes nothing."""
        return ""

    module = _module("bare", nothing=nothing)

    class Bare(Plugin):
        """A function that takes no call."""

        modules = (module,)

    with pytest.raises(TypeError, match=r"def nothing\(call, \.\.\.\)"):
        Registry(skills_from="files").register("bare", Bare)
