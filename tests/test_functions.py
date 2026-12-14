"""An action that is a plain function of a module: the function a test calls
is the function the dispatcher runs."""

from __future__ import annotations

import types
from dataclasses import dataclass
from typing import Any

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
    found = Registry()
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


def test_a_replacement_in_a_module_applies_to_the_next_binding(registry, monkeypatch):
    """An existing binding keeps the function captured before replacement."""
    found = registry.resolve(
        "create", {"path": "shelf/lend", "book": "b12", "to": "mira"}
    )
    assert isinstance(found, Bound)
    # as any other use of the name: the action is looked up where it is defined
    monkeypatch.setattr(
        shelf_functions, "lend", lambda call, **said: f"stubbed for {said['to']}"
    )
    assert found.run(Call("ada")) == "mira has b12 (home), recorded by ada"
    asked = registry.resolve(
        "create", {"path": "shelf/lend", "book": "b12", "to": "ben"}
    )
    assert isinstance(asked, Bound) and asked.run(Call("ada")) == "stubbed for ben"
    # the arguments are still checked against the function that was registered
    with pytest.raises(DispatchError, match="`to` is missing"):
        registry.resolve("create", {"path": "shelf/lend", "book": "b12"})
    monkeypatch.undo()
    assert asked.run(Call("ada")) == "stubbed for ben"


def test_a_replacement_method_applies_to_the_next_binding(monkeypatch):
    """Replacing a method leaves prepared calls unchanged."""

    class Bench(Plugin):
        """A bench."""

        @action(GET)
        def go(self, call: Any, *, thing: str) -> str:
            """Look."""
            return f"saw {thing}"

    registry = Registry()
    registry.register("lab", Bench)
    found = registry.resolve("get", {"path": "lab/go", "thing": "coin"})
    assert isinstance(found, Bound) and found.run(None) == "saw coin"
    monkeypatch.setattr(Bench, "go", lambda self, call, **said: "stubbed")
    assert found.run(None) == "saw coin"
    fresh = registry.resolve("get", {"path": "lab/go", "thing": "coin"})
    assert isinstance(fresh, Bound) and fresh.run(None) == "stubbed"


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

    registry = Registry()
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

    registry = Registry()
    registry.register("ours", Ours)
    assert registry.packages["ours"].actions == {}


def test_a_function_with_a_second_name_stops_the_start():
    add = _tagged()
    module = _module("twice", add=add, also=add)

    class Twice(Plugin):
        """One function under two names."""

        modules = (module,)

    with pytest.raises(TypeError, match="has a second name, 'also'"):
        Registry().register("twice", Twice)


def test_a_name_that_two_modules_define_stops_the_start():
    first = _module("first", add=_tagged())
    second = _module("second", add=_tagged())

    class Two(Plugin):
        """Two modules that both define add."""

        modules = (first, second)

    with pytest.raises(TypeError, match="two/add is defined twice: second has it"):
        Registry().register("two", Two)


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
        Registry().register("clash", Clash)


def test_what_modules_lists_must_be_modules():
    class Wrong(Plugin):
        """Names a function where a module is due."""

        modules = (lend,)  # type: ignore[assignment]

    with pytest.raises(TypeError, match="`modules` lists modules"):
        Registry().register("wrong", Wrong)


# --- what stands before the `*` is the host's, handed over by name ---------------


@dataclass
class Lab:
    """What a host hands to a call: a connection and who is calling."""

    conn: str
    viewer: str


def _one(fn: Any, *, name: str = "go") -> Registry:
    """A registry with one package, `lab`, whose one action is this function."""
    fn.__name__ = name
    module = _module("lab_functions", **{name: action(GET)(fn)})
    plugin = type("LabPlugin", (Plugin,), {"__doc__": "A lab.", "modules": (module,)})
    registry = Registry()
    registry.register("lab", plugin)
    return registry


def _ask(registry: Registry, call: Any, **arguments: Any) -> str:
    found = registry.resolve("get", {"path": "lab/go", **arguments})
    assert isinstance(found, Bound)
    return found.run(call)


def test_a_function_is_handed_the_parts_of_the_call_it_names():
    def parts(conn: str, viewer: str, *, thing: str) -> str:
        """Look."""
        return f"{viewer} looks at {thing} over {conn}"

    registry = _one(parts)
    lab = Lab("a connection", "ada")
    assert registry.action("lab", "go").hands == ("conn", "viewer")
    assert _ask(registry, lab, thing="coin") == "ada looks at coin over a connection"
    # which is what a test calls it with, and nothing else
    assert parts("a connection", "ada", thing="coin") == _ask(
        registry, lab, thing="coin"
    )


def test_a_function_names_only_what_it_needs_and_call_is_the_call_itself():
    def one(viewer: str, *, thing: str) -> str:
        """Look."""
        return f"{viewer}: {thing}"

    def whole(call: Lab, *, thing: str) -> str:
        """Look."""
        return f"{call.viewer}: {thing}"

    def both(call: Lab, conn: str, *, thing: str) -> str:
        """Look."""
        return f"{call.viewer}: {thing} over {conn}"

    def nothing(*, thing: str) -> str:
        """Look."""
        return f"nobody: {thing}"

    lab = Lab("a connection", "ada")
    assert _ask(_one(one), lab, thing="coin") == "ada: coin"
    assert _ask(_one(whole), lab, thing="coin") == "ada: coin"
    assert _ask(_one(both), lab, thing="coin") == "ada: coin over a connection"
    # a function that needs nothing of the host asks for nothing
    assert _one(nothing).action("lab", "go").hands == ()
    assert _ask(_one(nothing), lab, thing="coin") == "nobody: coin"
    assert _ask(_one(nothing), None, thing="coin") == "nobody: coin"


def test_what_stands_before_the_star_is_no_argument_of_the_call():
    def parts(conn: str, viewer: str, *, thing: str) -> str:
        """Look at a thing.

        Args:
            thing: What to look at, e.g. "coin".
        """
        return thing

    registry = _one(parts)
    assert [p.name for p in registry.action("lab", "go").params] == ["thing"]
    said = registry.help("lab/go")
    assert "conn" not in said and "viewer" not in said
    with pytest.raises(DispatchError) as refused:
        registry.resolve("get", {"path": "lab/go", "thing": "coin", "viewer": "eve"})
    assert refused.value.message == "lab/go: unknown argument `viewer`"


def test_a_method_is_handed_the_parts_of_the_call_as_a_function_is():
    class Bench(Plugin):
        """A bench."""

        @action(GET)
        def go(self, viewer: str, *, thing: str) -> str:
            """Look."""
            return f"{viewer}: {thing}"

    registry = Registry()
    registry.register("lab", Bench)
    assert registry.action("lab", "go").hands == ("viewer",)
    assert _ask(registry, Lab("a connection", "ada"), thing="coin") == "ada: coin"


def test_a_call_that_does_not_hold_what_a_function_names_is_refused(caplog):
    def parts(conn: str, badge: str, *, thing: str) -> str:
        """Look."""
        raise AssertionError("the function is not reached")

    registry = _one(parts)
    found = registry.resolve("get", {"path": "lab/go", "thing": "coin"})
    assert isinstance(found, Bound)
    with pytest.raises(DispatchError) as refused:
        found.run(Lab("a connection", "ada"))
    assert refused.value.render() == (
        "[error:Unavailable] lab/go was written for another server: it needs"
        " `badge`, which a call here does not have\n"
        "hint: no call repairs it, and you cannot: tell the person that the"
        " operator of this server has to look at its log"
    )
    # a host that hands nothing lacks the first name already
    with pytest.raises(DispatchError, match="it needs `conn`"):
        found.run(None)
    assert caplog.messages[0] == (
        "lab/go asks for `badge`, which a call of this host does not hold: 'Lab'"
    )


def test_an_argument_that_stands_before_the_star_stops_the_registration():
    def slipped(call: Any, thing: str) -> str:
        """Look at a thing.

        Args:
            thing: What to look at, e.g. "coin".
        """
        return thing

    with pytest.raises(TypeError) as caught:
        _one(slipped)
    assert str(caught.value) == (
        "lab/go: thing stands before the `*`, where the host hands things over;"
        " an argument of the call stands after it: def go(call, *, thing, ...)"
    )
