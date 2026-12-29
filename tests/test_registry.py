"""The dispatcher on a toy plugin: paths, risk levels, reflection, help."""

from __future__ import annotations

import datetime
import enum
import json
from collections.abc import AsyncIterator, Callable
from typing import Any, Literal, assert_type, get_type_hints

import pytest

import mcp_dispatch
from mcp_dispatch import (
    CREATE,
    DESTROY,
    GET,
    Bound,
    DispatchError,
    Help,
    Plugin,
    PluginError,
    Registry,
    Tool,
    action,
    errors,
    lenient,
    searches,
    standard_tools,
)
from mcp_dispatch import registry as registry_module
from mcp_dispatch.docs import Doc, parse
from mcp_dispatch.registry import MAX_CALLS, repaired
from mcp_dispatch.skills import example_calls
from tests.helpers import Point

CALLS: list[tuple[str, dict]] = []


class Flipper(Plugin):
    """Flips things over, for the tests."""

    @action(GET)
    def look(self, call: Any, *, thing: str, times: int = 1) -> str:
        """Look at a thing.

        Args:
            thing: What to look at, e.g. "coin".
            times: How often, e.g. 2.

        Returns:
            What was seen.

        Example:
            get {"path": "flipper/look", "thing": "coin"}
        """
        # internal: this comment must never reach the help
        CALLS.append(("look", {"thing": thing, "times": times}))
        return f"saw {thing} x{times}"

    @action(CREATE, kinds=["coin"])
    def flip(
        self,
        call: Any,
        *,
        side: Literal["heads", "tails"],
        tags: list[str] | None = None,
    ) -> str:
        """Flip a coin.

        Args:
            side: The side to land on, e.g. "heads".
            tags: Labels, e.g. ["lucky"].

        Returns:
            The side.

        Example:
            create {"path": "flipper/flip", "side": "heads"}
        """
        CALLS.append(("flip", {"side": side, "tags": tags}))
        return side

    @action(DESTROY)
    def smash(self, call: Any) -> str:
        """Smash the coin."""
        CALLS.append(("smash", {}))
        return "gone"

    def internal(self, call: Any) -> str:
        return "never published"

    def _helper(self) -> str:
        return "never published"


class Side(enum.Enum):
    HEADS = "heads"
    TAILS = "tails"


class Mint(Plugin):
    """Strikes coins: its defaults are written in Python, not in JSON."""

    @action(CREATE)
    def strike(
        self,
        call: Any,
        *,
        side: Side = Side.HEADS,
        day: datetime.date = datetime.date(2026, 1, 2),
        sizes: tuple[int, ...] = (2, 3),
    ) -> str:
        """Strike a coin.

        Args:
            side: The side that shows, e.g. "tails".
            day: The day it is struck, e.g. "2026-03-04".
            sizes: Its width and its height, e.g. [2, 3].
        """
        CALLS.append(("strike", {"side": side, "day": day, "sizes": sizes}))
        return "struck"


@pytest.fixture
def registry() -> Registry:
    CALLS.clear()
    found = Registry()
    found.register("flipper", Flipper)
    return found


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Installs these entry points, whatever the group that is looked in."""

    def install(*points: Point) -> None:
        monkeypatch.setattr(registry_module, "entry_points", lambda group: points)

    return install


def run(found: Help | Bound) -> str:
    assert isinstance(found, Bound)
    return found.run(None)


def refused(registry: Registry, tool: str, arguments: dict) -> DispatchError:
    with pytest.raises(DispatchError) as caught:
        registry.resolve(tool, arguments)
    assert CALLS == []  # a refused call reaches no function
    return caught.value


def test_a_plugin_can_use_the_full_registry_that_registered_it() -> None:
    """The runtime and the public type must agree on the concrete registry."""

    class Reader(Plugin):
        def host(self) -> Registry:
            return self.registry

    host = Registry()
    plugin = host.register("reader", Reader).plugin
    assert isinstance(plugin, Reader)
    assert plugin.host() is host
    assert_type(plugin.registry, Registry)
    assert plugin.registry.package("reader").plugin is plugin
    assert plugin.registry.resolve(GET, {"path": "?"}) == Help(host.help(""))
    assert get_type_hints(Plugin)["registry"] is Registry


def test_a_path_calls_the_function_with_flat_arguments(registry):
    answer = run(registry.resolve("get", {"path": "flipper/look", "thing": "coin"}))
    assert answer == "saw coin x1"
    assert CALLS == [("look", {"thing": "coin", "times": 1})]


def test_only_tagged_methods_are_actions(registry):
    assert sorted(registry.packages["flipper"].actions) == ["flip", "look", "smash"]
    for name in ("internal", "_helper", "skills_dir"):
        err = refused(registry, "get", {"path": f"flipper/{name}"})
        assert err.code == "NotFound"


def test_a_path_through_the_wrong_tool_is_refused_and_names_the_right_one(registry):
    for tool in ("get", "destroy", "share"):
        err = refused(registry, tool, {"path": "flipper/flip", "side": "heads"})
        assert err.code == "BadInput"
        assert "`create`" in err.message and f"`{tool}`" in err.message
    err = refused(registry, "create", {"path": "flipper/smash"})
    assert "`destroy`" in err.message


def test_a_package_that_is_not_installed_says_so(registry):
    err = refused(registry, "get", {"path": "pcb/route"})
    assert err.code == "NotFound" and "'pcb'" in err.message
    assert err.hint == "installed: flipper"
    # where nothing is shown there is nothing to name: no hint, not an empty one
    for path in ("pcb/route", "pcb/?", "pcb/route?"):
        err = refused(Registry(), "get", {"path": path})
        assert err.hint is None
        assert err.render() == "[error:NotFound] no package 'pcb' is installed here"


@pytest.mark.parametrize(
    "path", [None, "", "  ", 5, "flipper", "a/b/c", "/look", "flipper/"]
)
def test_a_path_is_package_then_action(registry, path):
    err = refused(registry, "get", {"path": path, "thing": "coin"})
    assert err.code == "BadInput" and "<package>/<action>" in err.message


def test_unknown_missing_and_wrongly_typed_arguments_come_from_the_signature(registry):
    err = refused(registry, "get", {"path": "flipper/look", "times": "often", "x": 1})
    assert err.code == "BadInput"
    assert "unknown argument `x`" in err.message
    assert "`thing` is missing" in err.message
    assert "`times`" in err.message and "integer" in err.message
    assert err.hint.startswith("flipper/look(thing, times=1)")
    # a string is not taken for a number's name, a number not for a string
    err = refused(registry, "get", {"path": "flipper/look", "thing": 5})
    assert "`thing`" in err.message and "string" in err.message
    # a fixed set of values is enforced and listed
    err = refused(registry, "create", {"path": "flipper/flip", "side": "edge"})
    assert '"heads", "tails"' in err.message


def test_values_are_converted_as_the_hints_say(registry):
    run(registry.resolve("get", {"path": "flipper/look", "thing": "c", "times": "3"}))
    # a list sent as its JSON text, as some clients do
    run(
        registry.resolve(
            "create", {"path": "flipper/flip", "side": "tails", "tags": '["a", "b"]'}
        )
    )
    assert CALLS == [
        ("look", {"thing": "c", "times": 3}),
        ("flip", {"side": "tails", "tags": ["a", "b"]}),
    ]


@pytest.mark.parametrize("tool", ["get", "create", "destroy", "share"])
def test_a_question_mark_returns_help_on_any_tool_and_calls_nothing(registry, tool):
    for path in ("?", "flipper/?", "flipper?", "flipper/smash?", "flipper/flip/side?"):
        found = registry.resolve(tool, {"path": path, "side": "heads", "junk": 1})
        assert isinstance(found, Help) and found.text
    assert CALLS == []


def test_help_walks_from_packages_to_one_argument(registry):
    def ask(path: str) -> str:
        found = registry.resolve("get", {"path": path})
        assert isinstance(found, Help)
        return found.text

    assert "- flipper: Flips things over, for the tests." in ask("?")
    package = ask("flipper/?")
    assert "through `get`:\n- flipper/look: Look at a thing." in package
    assert "through `create`:\n- flipper/flip: Flip a coin." in package
    assert "through `destroy`:\n- flipper/smash: Smash the coin." in package
    assert "internal" not in package and "_helper" not in package
    one = ask("flipper/flip?")
    assert one.startswith("flipper/flip (tool: create): Flip a coin.")
    assert "Works on: coin" in one
    assert '- side (one of "heads", "tails"; required): The side to land on' in one
    assert '- tags (list of string; default null): Labels, e.g. ["lucky"].' in one
    assert 'Example: create {"path": "flipper/flip", "side": "heads"}' in one
    assert ask("flipper/flip/?") == one
    assert ask("flipper/look/times?") == (
        "flipper/look/times (integer; default 1): How often, e.g. 2."
    )
    assert "Arguments: none" in ask("flipper/smash?")
    # the comment block below a docstring is not part of the help
    assert "internal" not in ask("flipper/look?")


def test_help_for_what_is_not_there(registry):
    assert refused(registry, "get", {"path": "pcb/?"}).code == "NotFound"
    assert refused(registry, "get", {"path": "flipper/fly?"}).code == "NotFound"
    err = refused(registry, "get", {"path": "flipper/look/speed?"})
    assert err.code == "NotFound" and err.hint == "flipper/look(thing, times=1)"
    err = refused(registry, "get", {"path": "flipper/look/times/more?"})
    assert err.code == "BadInput"


def test_help_for_everything_says_so_where_no_package_is_installed(registry):
    form = (
        'A call is one tool and one JSON object: "path" is "<package>/<action>",'
        " every other key is an argument of that action."
    )
    assert registry.help("").splitlines()[:4] == [
        "Packages installed here:",
        "- flipper: Flips things over, for the tests.",
        "",
        form,
    ]
    # the package that reads the skills is not shown where there is no skill
    found = Registry().resolve("get", {"path": "?"})
    assert isinstance(found, Help)
    bare = found.text.splitlines()
    assert bare[:3] == ["No package is installed here.", "", form]
    assert "Packages installed here" not in found.text and "Search:" not in found.text
    # what follows is the same: the tools, several calls at once, what to ask next
    assert bare[2:] == registry.help("").splitlines()[3:]


def test_what_cannot_be_an_action_is_refused_when_it_is_registered():
    def register(method):
        cls = type("Bad", (Plugin,), {"go": method})
        Registry().register("bad", cls)

    with pytest.raises(TypeError, match="'path'"):
        register(action(GET)(lambda self, call, *, path: ""))
    with pytest.raises(TypeError, match="'calls'"):
        register(action(GET)(lambda self, call, *, calls: ""))
    with pytest.raises(TypeError, match="type hint"):
        register(action(GET)(lambda self, call, *, thing: ""))
    with pytest.raises(TypeError, match="named parameter"):
        register(action(GET)(lambda self, call, **rest: ""))
    with pytest.raises(TypeError, match="name of a tool"):
        action(None)
    with pytest.raises(ValueError, match="takes no action"):
        action("search")
    with pytest.raises(TypeError, match="list of kind names"):
        action(GET, kinds="coin")

    registry = Registry()
    registry.register("flipper", Flipper)
    with pytest.raises(ValueError, match="registered already"):
        registry.register("flipper", Flipper)
    with pytest.raises(ValueError, match="lower case"):
        registry.register("Flip/per", Flipper)
    with pytest.raises(TypeError, match="not a Plugin"):
        registry.register("thing", dict)


def test_an_async_method_is_refused_as_an_action_and_as_a_search():
    class Slow(Plugin):
        """Slow."""

        @action(GET)
        async def go(self, call: Any) -> str:
            """Go."""
            return ""

    class Sought(Plugin):
        """Sought."""

        @searches(kinds=["coin"])
        async def find(self, call: Any, *, q: str) -> str:
            """Find."""
            return q

    # with `yield` it is an async generator, and an `async def` all the same
    class Stream(Plugin):
        """Stream."""

        @action(GET)
        async def go(self, call: Any) -> AsyncIterator[str]:
            """Go."""
            yield ""

    class Trickle(Plugin):
        """Trickle."""

        @searches()
        async def find(self, call: Any, *, q: str) -> AsyncIterator[str]:
            """Find."""
            yield q

    for package, plugin, method in (
        ("slow", Slow, "go"),
        ("sought", Sought, "find"),
        ("stream", Stream, "go"),
        ("trickle", Trickle, "find"),
    ):
        registry = Registry()
        with pytest.raises(TypeError) as caught:
            registry.register(package, plugin)
        assert str(caught.value) == (
            f"{package}/{method} is `async def`; an action is a plain `def` that"
            " returns text"
        )
        assert package not in registry.packages


def test_a_default_is_shown_as_it_is_written_in_json():
    CALLS.clear()
    registry = Registry()
    registry.register("mint", Mint)
    # an enum by its value, a date by its ISO text, a tuple as a list: in help
    found = registry.resolve("get", {"path": "mint/strike?"})
    assert isinstance(found, Help)
    assert found.text.splitlines() == [
        "mint/strike (tool: create): Strike a coin.",
        "Arguments:",
        '- side (one of "heads", "tails"; default "heads"): The side that shows,'
        ' e.g. "tails".',
        '- day (string; default "2026-01-02"): The day it is struck,'
        ' e.g. "2026-03-04".',
        "- sizes (list of integer; default [2, 3]): Its width and its height,"
        " e.g. [2, 3].",
    ]
    assert registry.help("mint/strike/side") == (
        'mint/strike/side (one of "heads", "tails"; default "heads"): The side that'
        ' shows, e.g. "tails".'
    )
    # in the signature a refused call is answered with
    err = refused(registry, "create", {"path": "mint/strike", "colour": "red"})
    assert err.message == "mint/strike: unknown argument `colour`"
    assert err.hint == (
        'mint/strike(side="heads", day="2026-01-02", sizes=[2, 3]); the path'
        ' "mint/strike?" explains them'
    )


def test_an_action_gets_a_default_as_python_has_it():
    CALLS.clear()
    registry = Registry()
    registry.register("mint", Mint)
    run(registry.resolve("create", {"path": "mint/strike"}))
    sent = {"side": "tails", "day": "2026-03-04", "sizes": [4, 5]}
    run(registry.resolve("create", {"path": "mint/strike", **sent}))
    got = [arguments for _, arguments in CALLS]
    assert got == [
        {"side": Side.HEADS, "day": datetime.date(2026, 1, 2), "sizes": (2, 3)},
        # and a value that was sent as its hint wants it
        {"side": Side.TAILS, "day": datetime.date(2026, 3, 4), "sizes": (4, 5)},
    ]


def test_a_default_that_cannot_be_written_as_json_is_refused_when_it_is_registered():
    nothing = object()

    class Odd(Plugin):
        """Odd."""

        @action(GET)
        def go(self, call: Any, *, thing: Any = nothing) -> str:
            """Go."""
            return ""

    registry = Registry()
    with pytest.raises(TypeError) as caught:
        registry.register("odd", Odd)
    assert str(caught.value) == (
        f"odd/go: the default of thing, {nothing!r}, cannot be written as JSON"
    )
    assert "odd" not in registry.packages


@pytest.mark.parametrize(
    ("hint", "default", "shown"),
    [
        (float, float("inf"), "inf"),
        (float, float("-inf"), "-inf"),
        (float, float("nan"), "nan"),
        (float | None, float("inf"), "inf"),
        (list[float], [0.5, float("inf")], "[0.5, inf]"),
        (dict[str, float], {"low": float("nan")}, "{'low': nan}"),
        # also where the hint does not say that it is a number
        (Any, float("inf"), "inf"),
        (list, [float("nan")], "[nan]"),
        (dict, {"low": (1.0, float("-inf"))}, "{'low': (1.0, -inf)}"),
    ],
)
def test_a_default_that_is_no_number_of_json_is_refused_when_it_is_registered(
    hint, default, shown
):
    # Python writes it as Infinity or NaN, which no JSON reader has to take
    def go(self: Any, call: Any, *, ratio: Any = default) -> str:
        """Go."""
        return ""

    go.__annotations__ = {"ratio": hint, "return": str}
    registry = Registry()
    with pytest.raises(TypeError) as caught:
        registry.register("odd", type("Odd", (Plugin,), {"go": action(GET)(go)}))
    assert str(caught.value) == (
        f"odd/go: the default of ratio, {shown}, cannot be written as JSON"
    )
    assert "odd" not in registry.packages


def test_a_method_that_yields_is_refused_when_it_is_registered():
    def go(self: Any, call: Any) -> Any:
        """Go."""
        yield "one"

    registry = Registry()
    for tag in (action(GET), searches()):
        with pytest.raises(TypeError) as caught:
            registry.register("slow", type("Slow", (Plugin,), {"go": tag(go)}))
        assert str(caught.value) == (
            "slow/go has a `yield`; an action is a plain `def` that returns text"
        )
    assert "slow" not in registry.packages


def test_a_type_that_cannot_be_written_as_json_stops_the_registration():
    def go(self: Any, call: Any, *, then: Callable[[], int]) -> str:
        """Go."""
        return ""

    with pytest.raises(TypeError) as caught:
        Registry().register("odd", type("Odd", (Plugin,), {"go": action(GET)(go)}))
    # found when the plugin is loaded, not when an assistant asks for help
    assert str(caught.value) == (
        "odd/go: the type of then, collections.abc.Callable[[], int], cannot be"
        " written as a JSON schema; an argument is one JSON key of the call: a"
        " str, int, float, bool, a list or dict of those, a Literal"
    )


def test_a_default_of_a_number_that_json_has_is_taken():
    def go(self: Any, call: Any, *, ratio: float = 1e308, low: float = -0.0) -> str:
        """Go."""
        return ""

    registry = Registry()
    registry.register("odd", type("Odd", (Plugin,), {"go": action(GET)(go)}))
    assert registry.action("odd", "go").signature() == "odd/go(ratio=1e+308, low=-0.0)"


def test_an_action_that_returns_no_text_fails(registry):
    class Odd(Plugin):
        """Odd."""

        @action(GET)
        def go(self, call: Any) -> str:
            """Go."""
            return 5  # type: ignore[return-value]

    registry.register("odd", Odd)
    with pytest.raises(TypeError, match="odd/go returned int"):
        run(registry.resolve("get", {"path": "odd/go"}))


def test_google_docstrings_are_read_into_their_parts():
    doc = parse(
        """Do a thing,
        in one sentence.

        More about it.

        Args:
            first: The first, e.g. "a".
                It goes on here.
            second (int): The second.

        Returns:
            Some text,
            on two lines.

        Example:
            get {"path": "x/y"}
        """
    )
    assert doc.summary == "Do a thing, in one sentence."
    assert doc.body == "More about it."
    assert doc.args == {
        "first": 'The first, e.g. "a". It goes on here.',
        "second": "The second.",
    }
    assert doc.returns == "Some text, on two lines."
    assert doc.example == 'get {"path": "x/y"}'
    assert doc.unprinted == ()
    assert parse(None).summary == ""
    assert parse(None) == parse("") == Doc()


def test_what_a_section_says_may_begin_on_the_line_of_its_name():
    doc = parse(
        """Do a thing.

        Args: first: The first, e.g. "a".

        Returns: Some text,
            on two lines.

        Example: get {"path": "x/y"}
        """
    )
    assert doc == Doc(
        summary="Do a thing.",
        args={"first": 'The first, e.g. "a".'},
        returns="Some text, on two lines.",
        example='get {"path": "x/y"}',
    )

    # as the help prints them
    def go(self: Any, call: Any) -> str:
        """Go.

        Returns: Text.

        Example: get {"path": "toy/go"}
        """
        return "gone"

    registry = Registry()
    registry.register("toy", type("Toy", (Plugin,), {"go": action(GET)(go)}))
    assert registry.help("toy/go").splitlines() == [
        "toy/go (tool: get): Go.",
        "Arguments: none",
        "Returns: Text.",
        'Example: get {"path": "toy/go"}',
    ]


def test_arguments_is_read_as_args():
    doc = parse(
        """Do a thing.

        Arguments:
            first: The first, e.g. "a".
            second: The second.
        """
    )
    assert doc.args == {"first": 'The first, e.g. "a".', "second": "The second."}
    assert doc.body == "" and doc.unprinted == ()


UNPRINTED = (
    "Attributes", "Note", "Notes", "Raises", "References", "See Also", "Todo",
    "Warning", "Warnings", "Warns", "Yields",
)  # fmt: skip


@pytest.mark.parametrize("name", UNPRINTED)
def test_a_section_that_help_does_not_print_is_a_section_of_its_own(name):
    doc = parse(
        f"""Do a thing.

        Args:
            first: The first, e.g. "a".

        {name}:
            Something help does not print.

        Returns:
            Some text.

        {name}: More of it,
            on two lines.

        Example:
            get {{"path": "x/y"}}

        {name}:
            And the last of it.
        """
    )
    # it runs into no section before it, wherever it stands
    assert doc == Doc(
        summary="Do a thing.",
        args={"first": 'The first, e.g. "a".'},
        returns="Some text.",
        example='get {"path": "x/y"}',
        unprinted=(name,),
    )


def test_the_sections_that_help_does_not_print_are_named_in_order_each_once():
    doc = parse(
        """Do a thing.

        Raises:
            ValueError: When there is nothing to do.

        Returns:
            Some text.

        Note:
            It is slow.

        Raises:
            KeyError: When it is not there.

        Yields:
            Nothing.
        """
    )
    assert doc.unprinted == ("Raises", "Note", "Yields")
    assert doc.returns == "Some text." and doc.body == ""
    # a name that is no section of a Google docstring is text like any other
    doc = parse("Do a thing.\n\nReturns:\n    Some text.\n\nCaveats:\n    Many.\n")
    assert doc.returns == "Some text. Caveats: Many." and doc.unprinted == ()


def test_help_does_not_print_what_stands_in_such_a_section():
    def go(self: Any, call: Any) -> str:
        """Go.

        Returns:
            Text.

        Raises:
            ValueError: When it cannot go.

        Example:
            get {"path": "toy/go"}
        """
        return "gone"

    registry = Registry()
    registry.register("toy", type("Toy", (Plugin,), {"go": action(GET)(go)}))
    assert registry.help("toy/go").splitlines() == [
        "toy/go (tool: get): Go.",
        "Arguments: none",
        "Returns: Text.",
        'Example: get {"path": "toy/go"}',
    ]


@pytest.mark.parametrize("name", UNPRINTED)
def test_such_a_name_before_a_sentence_of_the_text_above_the_sections_is_no_section(
    name,
):
    doc = parse(
        f"""Do a thing.

        {name}: it does it only once,
        however often it is asked.

        More about it.

        Args:
            first: The first, e.g. "a".

        Returns:
            Some text.
        """
    )
    assert doc == Doc(
        summary="Do a thing.",
        body=f"{name}: it does it only once, however often it is asked.\nMore about it.",
        args={"first": 'The first, e.g. "a".'},
        returns="Some text.",
    )
    # on the first line it is what the action does
    assert parse(f"{name}: do a thing.\n\nMore about it.") == Doc(
        summary=f"{name}: do a thing.", body="More about it."
    )


@pytest.mark.parametrize("name", UNPRINTED)
def test_such_a_name_alone_on_its_line_is_a_section_also_above_the_others(name):
    doc = parse(
        f"""Do a thing.

        More about it.

        {name}:
            It does it only once.

        Args:
            first: The first, e.g. "a".
        """
    )
    assert doc == Doc(
        summary="Do a thing.",
        body="More about it.",
        args={"first": 'The first, e.g. "a".'},
        unprinted=(name,),
    )


@pytest.mark.parametrize("section", ["Args", "Returns", "Example"])
def test_such_a_name_before_a_sentence_is_a_section_once_the_sections_have_begun(
    section,
):
    lines = {
        "Args": 'Args:\n    first: The first, e.g. "a".',
        "Returns": "Returns:\n    Some text.",
        "Example": 'Example:\n    get {"path": "x/y"}',
    }
    doc = parse(f"Do a thing.\n\n{lines[section]}\n\nNote: it does it only once.\n")
    assert doc.unprinted == ("Note",) and doc.body == ""
    assert (doc.args, doc.returns, doc.example) == (
        {"first": 'The first, e.g. "a".'} if section == "Args" else {},
        "Some text." if section == "Returns" else "",
        'get {"path": "x/y"}' if section == "Example" else "",
    )
    # above them the same line is text, and a later one of that name a section
    doc = parse(
        f"Do a thing.\n\nNote: it is slow.\n\n{lines[section]}\n\nNote: once only.\n"
    )
    assert doc.body == "Note: it is slow." and doc.unprinted == ("Note",)


def test_help_prints_a_sentence_of_the_text_that_begins_with_such_a_name():
    def go(self: Any, call: Any) -> str:
        """Go.

        Warning: it cannot be called back.
        It is gone for good.

        Note: it goes only once.

        Returns:
            Text.

        Note: this is no part of what comes back.
        """
        return "gone"

    registry = Registry()
    registry.register("toy", type("Toy", (Plugin,), {"go": action(GET)(go)}))
    assert registry.help("toy/go").splitlines() == [
        "toy/go (tool: get): Go.",
        "Warning: it cannot be called back. It is gone for good.",
        "Note: it goes only once.",
        "Arguments: none",
        "Returns: Text.",
    ]
    assert registry.action("toy", "go").doc.unprinted == ("Note",)


def test_example_calls_are_found_by_their_one_shape():
    text = (
        'First get {"path": "a/b", "q": "x {y}"} and then\n'
        'create {"path": "a/c", "tags": ["t"]}. To get a note, share {"path": "a/d"}'
    )
    assert list(example_calls(text)) == [
        ("get", {"path": "a/b", "q": "x {y}"}),
        ("create", {"path": "a/c", "tags": ["t"]}),
        ("share", {"path": "a/d"}),
    ]
    with pytest.raises(ValueError, match="not JSON"):
        list(example_calls('get {"path": "a/b",}'))
    with pytest.raises(ValueError, match="no path"):
        list(example_calls('get {"q": "x"}'))
    # a search takes none
    assert list(example_calls('Then search {"q": "x", "t": "coin"}.')) == [
        ("search", {"q": "x", "t": "coin"})
    ]
    # a host's own tools are looked for when it names them
    assert list(example_calls('get {"q": 1} read {"path": "a/b"}', ("read",))) == [
        ("read", {"path": "a/b"})
    ]
    # several calls in one are an example each
    assert list(
        example_calls('create {"calls": [{"path": "a/b"}, {"path": "a/c"}]}')
    ) == [
        ("create", {"path": "a/b"}),
        ("create", {"path": "a/c"}),
    ]
    with pytest.raises(ValueError, match="no path"):
        list(example_calls('create {"calls": [{"path": "a/b"}, {"x": 1}]}'))


def test_several_calls_in_one_are_taken_apart(registry):
    one = {"path": "flipper/look", "thing": "coin"}
    assert registry.batch(one) is None
    calls = [one, {"path": "flipper/look", "thing": "cup"}]
    found = registry.batch({"calls": calls})
    assert found.calls == calls and found.repairs == ()
    # a list sent as its JSON text, and a call sent as its JSON text
    found = registry.batch({"calls": '[{"path": "flipper/look?"}]'})
    assert found.calls == [{"path": "flipper/look?"}] and found.repairs == ()
    found = registry.batch({"calls": [one, "{path: 'flipper/look', thing=cup}"]})
    assert found.calls == calls
    assert found.repairs == (
        "call 2 (unquoted key `path`, single quotes, unquoted key `thing`,"
        " `=` for `:`, unquoted text `cup`)",
    )
    assert CALLS == []  # taking apart calls nothing


@pytest.mark.parametrize(
    "arguments",
    [
        {"calls": []},
        {"calls": "flipper/look"},
        {"calls": '[{"path": "flipper/look" "thing": "coin"}]'},
        {"calls": [{"path": "flipper/look"}, "[1, 2"]},
        {"calls": {"path": "flipper/look"}},
        {"calls": [{"path": "flipper/look"}, "flipper/look"]},
        {"calls": [{"path": "flipper/look"}], "path": "flipper/look"},
        {"calls": [{"path": "flipper/look"}], "thing": "coin"},
        {"calls": [{"path": "flipper/look", "thing": "c"}] * (MAX_CALLS + 1)},
    ],
)
def test_a_list_of_calls_that_is_not_one_is_refused_whole(registry, arguments):
    with pytest.raises(DispatchError) as caught:
        registry.batch(arguments)
    assert caught.value.code == "BadInput"
    assert CALLS == []


def test_a_refused_list_of_calls_shows_the_form_of_its_tool(registry):
    mixed = {"calls": [{"path": "flipper/look"}], "thing": "coin"}
    with pytest.raises(DispatchError) as caught:
        registry.batch(mixed, "get")
    assert caught.value.message == (
        '"calls" stands alone: each call inside it has its own "path" and arguments'
    )
    assert caught.value.hint == '{"calls": [{"path": "<package>/<action>", ...}, ...]}'
    # a search has no path, and the refusal of a list of searches names none
    not_lists: tuple[dict[str, Any], ...] = (
        {"calls": [{"q": "coin"}], "q": "cup"},
        {"calls": []},
        {"calls": {"q": "coin"}},
        {"calls": '[{"q": "coin" "t": "cup"}]'},
    )
    for arguments in not_lists:
        with pytest.raises(DispatchError) as caught:
            registry.batch(arguments, "search")
        assert "path" not in caught.value.render(), arguments
        assert caught.value.hint == '{"calls": [{"q": "<words>", ...}, ...]}'
    with pytest.raises(DispatchError) as caught:
        registry.batch({"calls": [{"q": "coin"}], "q": "cup"}, "search")
    assert caught.value.message == (
        '"calls" stands alone: each call inside it has its own "q" and arguments'
    )


def test_the_limit_of_calls_in_one_is_allowed(registry):
    calls = [{"path": "flipper/look", "thing": "c"}] * MAX_CALLS
    assert len(registry.batch({"calls": calls}).calls) == MAX_CALLS


def test_a_call_inside_a_list_cannot_hold_a_list(registry):
    err = refused(registry, "get", {"path": "flipper/look", "calls": []})
    assert err.code == "BadInput" and '"calls"' in err.message


# --- the one search -----------------------------------------------------------


class Coins(Plugin):
    """Coins."""

    @searches(kinds=["coin", "medal"])
    def find(self, call: Any, *, q: str, year: int | None = None) -> str:
        """Find coins.

        Args:
            q: Words, e.g. "silver".
            year: The year struck, e.g. 1921.
        """
        CALLS.append(("coins", {"q": q, "year": year}))
        return f"coins for {q}"

    @action(GET)
    def look(self, call: Any) -> str:
        """Look."""
        return "looked"


class Drawer(Plugin):
    """Everything else."""

    @searches()
    def find(self, call: Any, *, q: str, t: str | None = None, n: int = 3) -> str:
        """Find anything.

        Args:
            q: Words, e.g. "silver".
            t: The kind, e.g. "stamp".
            n: How many, e.g. 2.
        """
        CALLS.append(("drawer", {"q": q, "t": t, "n": n}))
        return f"things for {q}"


@pytest.fixture
def shelves() -> Registry:
    CALLS.clear()
    found = Registry()
    found.register("coins", Coins)
    found.register("drawer", Drawer)
    return found


def test_a_search_with_a_kind_goes_to_the_package_that_finds_it(shelves):
    assert run(shelves.resolve("search", {"t": "coin", "q": "x"})) == ("coins for x")
    # a kind nobody names goes to the package that takes any, which is told it
    run(shelves.resolve("search", {"t": " Stamp ", "q": "x"}))
    assert CALLS == [
        ("coins", {"q": "x", "year": None}),
        ("drawer", {"q": "x", "t": " Stamp ", "n": 3}),
    ]


def test_several_kinds_in_one_t_are_refused_with_the_calls_to_send(shelves):
    # "coin,stamp" is how a host with one search over many kinds takes them;
    # here it went to the package that takes any kind, as a kind of that name
    err = refused(shelves, "search", {"t": "coin, Stamp", "q": "silver"})
    assert err.render() == (
        "[error:BadInput] `t` names one kind, not several\n"
        "next: nothing was done; send one call for each kind: search"
        ' {"calls": [{"q": "silver", "t": "coin"}, {"q": "silver", "t": "Stamp"}]}'
    )
    assert CALLS == []
    # the calls it names are calls: each is resolved as it stands and goes
    # to the package that finds its kind
    said = err.hint.split("search ", 1)[1]
    batch = shelves.batch(json.loads(said), "search")
    assert batch is not None
    assert [run(shelves.resolve("search", one)) for one in batch.calls] == [
        "coins for silver",
        "things for silver",
    ]
    # the other arguments of the call are kept in each
    CALLS.clear()
    err = refused(shelves, "search", {"t": "coin,medal", "q": "silver", "year": 1921})
    assert err.hint.endswith(
        '{"calls": [{"q": "silver", "year": 1921, "t": "coin"},'
        ' {"q": "silver", "year": 1921, "t": "medal"}]}'
    )


@pytest.mark.parametrize("every", ["*", "all", " Any "])
def test_a_t_that_means_every_kind_is_refused_with_the_search_without_it(
    shelves, every
):
    err = refused(shelves, "search", {"t": every, "q": "silver"})
    assert err.render() == (
        "[error:BadInput] `t` names one kind; without it every kind is searched\n"
        'next: nothing was done; send search {"q": "silver"}'
    )
    assert CALLS == []
    assert isinstance(shelves.resolve("search", {"q": "silver"}), Bound)


def test_a_search_without_a_kind_asks_every_package_that_takes_the_arguments(shelves):
    answer = run(shelves.resolve("search", {"q": "silver"}))
    # the package that takes any kind first, each under its name
    assert answer == "[drawer]\nthings for silver\n\n[coins]\ncoins for silver"
    CALLS.clear()
    # `year` is only the coins' and `n` only the drawer's
    assert run(shelves.resolve("search", {"q": "s", "year": 1921})) == ("coins for s")
    assert run(shelves.resolve("search", {"q": "s", "n": 1})) == ("things for s")
    assert [name for name, _ in CALLS] == ["coins", "drawer"]


def test_a_search_nobody_can_take_is_refused_with_a_signature(shelves):
    err = refused(shelves, "search", {"query": "silver"})
    assert err.code == "BadInput" and "unknown argument `query`" in err.message
    assert err.hint.startswith("search(q, t=null, n=3)")
    # with a kind, the refusal is that package's
    err = refused(shelves, "search", {"t": "coin", "q": "s", "n": 1})
    assert "unknown argument `n`" in err.message
    assert err.hint.startswith("search(q, year=null)")
    # one kind per call
    err = refused(shelves, "search", {"t": ["coin", "medal"], "q": "s"})
    assert "one kind" in err.message
    # the hint names the call to send, with kinds that are found here
    assert err.hint == (
        'for several kinds send several calls: search {"calls":'
        ' [{"q": "<words>", "t": "coin"}, {"q": "<words>", "t": "medal"}]}'
    )
    hinted = list(shelves.example_calls(err.hint))
    assert [tool for tool, _ in hinted] == ["search", "search"]
    for tool, arguments in hinted:
        assert isinstance(shelves.resolve(tool, arguments), Bound)


def test_the_search_is_a_tool_of_its_own_and_takes_no_path(shelves):
    # one way to search: as a path of another tool it is refused, and the
    # refusal names the call to send
    for tool in ("get", "create", "destroy", "share"):
        err = refused(shelves, tool, {"path": "search", "q": "s", "t": "coin"})
        assert err.code == "BadInput" and "a tool of its own" in err.message
        assert err.hint == 'nothing was done; send search {"q": "s", "t": "coin"}'
    # the one use of a path on the search tool is help
    assert isinstance(shelves.resolve("search", {"path": "?"}), Help)
    assert isinstance(shelves.resolve("search", {"path": "search?"}), Help)
    assert isinstance(shelves.resolve("search", {"path": " coins/look? "}), Help)
    # any other is refused, and the refusal names the search to send
    for path in ("search", "", "  ", "coins", "coins/nothing", "a/b/c", 5):
        err = refused(shelves, "search", {"path": path, "t": "coin", "q": "x"})
        assert err.code == "BadInput", path
        assert err.message == "the `search` tool takes no path", path
        assert err.hint == 'nothing was done; send search {"t": "coin", "q": "x"}'
        ((tool, arguments),) = shelves.example_calls(err.hint)
        assert isinstance(shelves.resolve(tool, arguments), Bound)
    err = refused(shelves, "search", {"path": "search"})
    assert err.hint == 'nothing was done; send search {"q": "<words>"}'
    # but for an action's path, which is told the tool it goes through
    err = refused(shelves, "search", {"path": "coins/look"})
    assert "goes through the `get` tool, not `search`" in err.message
    with pytest.raises(ValueError, match="no tool 'read'"):
        shelves.resolve("read", {"path": "coins/look"})


def test_a_kind_nobody_finds(registry):
    class Only(Plugin):
        """Only coins."""

        @searches(kinds=["coin"])
        def find(self, call: Any, *, q: str) -> str:
            """Find."""
            return q

    # the flipper has no search: nothing is searched, with a kind or without
    err = refused(registry, "search", {"q": "x"})
    assert err.render() == "[error:NotFound] nothing installed here can be searched"
    err = refused(registry, "search", {"t": "stamp", "q": "x"})
    assert err.render() == (
        "[error:NotFound] nothing installed here finds the kind 'stamp'"
    )
    # the kinds that are found are named where a package names some
    registry.register("only", Only)
    err = refused(registry, "search", {"t": "stamp", "q": "x"})
    assert err.render() == (
        "[error:NotFound] nothing installed here finds the kind 'stamp'\n"
        "next: kinds: coin"
    )


def test_a_search_is_no_path_of_its_package(shelves):
    assert sorted(shelves.packages["coins"].actions) == ["look"]
    assert refused(shelves, "get", {"path": "coins/find", "q": "x"}).code == "NotFound"
    assert (
        refused(shelves, "get", {"path": "coins/search", "q": "x"}).code == "NotFound"
    )
    with pytest.raises(ValueError, match="is the search, not a package"):
        Registry().register("search", Coins)

    class Twice(Plugin):
        """Two searches."""

        @searches()
        def one(self, call: Any, *, q: str) -> str:
            """One."""
            return q

        @searches()
        def two(self, call: Any, *, q: str) -> str:
            """Two."""
            return q

    with pytest.raises(TypeError, match="two searches"):
        Registry().register("twice", Twice)
    with pytest.raises(TypeError, match="list of kind names"):
        searches(kinds="coin")


def test_help_for_the_search(shelves):
    def ask(path: str) -> str:
        found = shelves.resolve("share", {"path": path})
        assert isinstance(found, Help)
        return found.text

    assert 'Search: the `search` tool searches all of them, search {"q":' in ask("?")
    assert "`search` takes no path." in ask("?")
    text = ask("search?")
    assert text.startswith(
        "search (a tool of its own, it takes no path): one search over everything"
        " installed."
    )
    assert (
        'For several kinds send several calls: search {"calls":'
        ' [{"q": "<words>", "t": "coin"}, {"q": "<words>", "t": "medal"}]}'
    ) in text
    # every call the help shows is one the search takes
    for shown in (text, ask("?")):
        found = list(shelves.example_calls(shown))
        assert found and {tool for tool, _ in found} == {"search"}
        for tool, arguments in found:
            assert isinstance(shelves.resolve(tool, arguments), Bound)
    # where no package names a kind, the kinds are blanks to fill
    plain = Registry()
    plain.register("drawer", Drawer)
    blank = plain.resolve("get", {"path": "search?"})
    assert isinstance(blank, Help)
    assert (
        'search {"calls": [{"q": "<words>", "t": "<kind>"},'
        ' {"q": "<words>", "t": "<another kind>"}]}'
    ) in blank.text
    assert "Kinds: coin, medal (coins); any other (drawer)" in text
    assert "[drawer] Find anything." in text and "[coins] Find coins." in text
    assert "- year (integer; default null): The year struck, e.g. 1921." in text
    assert ask("search/year?") == (
        "search/year for coins (integer; default null): The year struck, e.g. 1921."
    )
    assert ask("search/t?").splitlines() == [
        "Kinds: coin, medal (coins); any other (drawer)",
        'search/t for drawer (string; default null): The kind, e.g. "stamp".',
    ]
    assert "found through the `search` tool: coin, medal" in ask("coins/?")
    assert refused(shelves, "get", {"path": "search/colour?"}).code == "NotFound"
    assert CALLS == []


# --- JSON sent as text ----------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value", "repairs"),
    [
        ('{"a": [1, 2.5, -3e2], "b": {"c": null, "d": true}}', None, ()),
        (
            '{"t"="mem", hops=2',
            {"t": "mem", "hops": 2},
            ("`=` for `:`", "unquoted key `hops`", "missing closing `}`"),
        ),
        (
            "[{'path': 'search', q: dog,}]",
            [{"path": "search", "q": "dog"}],
            (
                "single quotes",
                "unquoted key `q`",
                "unquoted text `dog`",
                "a trailing comma",
            ),
        ),
        (
            '{"a": True, "b": False, "c": None}',
            {"a": True, "b": False, "c": None},
            ("`True` for `true`", "`False` for `false`", "`None` for `null`"),
        ),
        ('["two\nlines"]', ["two\nlines"], ("a line break inside a string",)),
        ("['it\\'s', \"q\\u00e9\"]", ["it's", "qé"], ("single quotes",)),
        ("[[1, 2], [3", [[1, 2], [3]], ("missing closing `]`",)),
    ],
)
def test_json_as_text_is_read_and_the_repairs_are_named(text, value, repairs):
    import json

    found, repaired_ = lenient.loads(text)
    assert found == (json.loads(text) if value is None else value)
    assert repaired_ == repairs


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        '{"a" 1}',
        "[1 2]",
        '{"a": 1} x',
        '{"a": }',
        '["open',
        "{1: 2}",
        '["\\x"]',
    ],
)
def test_json_as_text_that_would_need_a_guess_is_refused(text):
    with pytest.raises(ValueError, match="at character"):
        lenient.loads(text)


def test_an_argument_sent_as_json_text_is_repaired_and_noted(registry):
    """The read-only view shows the repaired values and records each repair."""
    found = registry.resolve(
        "create", {"path": "flipper/flip", "side": "heads", "tags": "['a', b]"}
    )
    assert isinstance(found, Bound)
    assert found.params["tags"] == ("a", "b")
    assert found.repairs == ("`tags` (single quotes, unquoted text `b`)",)
    # a text argument is never read as JSON, whatever it looks like
    found = registry.resolve("get", {"path": "flipper/look", "thing": "{'a': b}"})
    assert isinstance(found, Bound)
    assert found.params["thing"] == "{'a': b}" and found.repairs == ()
    # what cannot be repaired is refused by the argument's type
    err = refused(
        registry, "create", {"path": "flipper/flip", "side": "heads", "tags": "[a b]"}
    )
    assert "`tags`" in err.message


def test_an_answer_says_what_was_repaired():
    assert repaired((), "the answer") == "the answer"
    assert repaired(("`tags` (single quotes)", "call 2 (a trailing comma)"), "ok") == (
        "note: JSON sent as text was repaired: `tags` (single quotes); call 2 (a"
        " trailing comma). Check that the call below did what you meant.\nok"
    )


# --- the tools are the host's -------------------------------------------------


def test_the_standard_tools_and_the_search():
    registry = Registry()
    assert list(registry.tools) == ["get", "create", "destroy", "share", "search"]
    assert [t.name for t in registry.host_tools] == [
        "get",
        "create",
        "destroy",
        "share",
    ]
    marks = {t.name: (t.writes, t.destructive) for t in registry.tools.values()}
    assert marks == {
        "get": (False, False), "create": (True, False), "destroy": (True, True),
        "share": (True, True), "search": (False, False),
    }  # fmt: skip
    assert registry.read_tool == "get"
    assert all(t.description for t in registry.tools.values())
    # a host says a tool in its own words, by its name
    told = standard_tools({"get": "Read the shelf."})
    assert told[0] == Tool("get", "Read the shelf.", writes=False)
    assert Registry(told, search="Search the shelf.").tools["search"].description == (
        "Search the shelf."
    )
    with pytest.raises(ValueError, match="not a standard tool: read"):
        standard_tools({"read": "x"})


def test_a_host_names_its_own_tools():
    class Notes(Plugin):
        """Notes."""

        @action("read")
        def show(self, call: Any) -> str:
            """Show."""
            return "shown"

        @action("write")
        def add(self, call: Any, *, text: str) -> str:
            """Add."""
            return text

    tools = [Tool("write", "Writes."), Tool("read", "Reads.", writes=False)]
    registry = Registry(tools)
    registry.register("notes", Notes)
    assert list(registry.tools) == ["write", "read", "search"]
    assert run(registry.resolve("read", {"path": "notes/show"})) == "shown"
    bound = registry.resolve("write", {"path": "notes/add", "text": "x"})
    assert isinstance(bound, Bound) and bound.tool.writes
    err = refused(registry, "read", {"path": "notes/add", "text": "x"})
    assert "goes through the `write` tool, not `read`" in err.message
    assert "Tools: `write` (writes), `read` (reads)." in registry.help("")
    # the skills are read through the first tool that only reads, and say so
    assert registry.read_tool == "read"
    assert registry.action("skill", "list").tool == "read"
    assert 'Example: read {"path": "skill/get", "name"' in registry.help("skill/get")
    assert list(registry.example_calls('read {"path": "notes/show"} get {"x": 1}')) == [
        ("read", {"path": "notes/show"})
    ]


def test_a_tag_for_a_tool_the_host_does_not_have_stops_the_registration():
    class Notes(Plugin):
        """Notes."""

        @action("write")
        def add(self, call: Any) -> str:
            """Add."""
            return ""

    with pytest.raises(ValueError) as caught:
        Registry().register("notes", Notes)
    assert str(caught.value) == (
        "notes/add is tagged for the tool 'write', which this host does not have;"
        " its tools are get, create, destroy, share"
    )


def test_what_a_host_cannot_list():
    with pytest.raises(ValueError, match="dispatcher's own tool"):
        Registry([Tool("get", "x", writes=False), Tool("search", "x", writes=False)])
    with pytest.raises(ValueError, match="listed twice"):
        Registry([Tool("get", "x", writes=False), Tool("get", "y")])
    with pytest.raises(ValueError, match="lower case"):
        Registry([Tool("Get", "x", writes=False)])
    with pytest.raises(ValueError, match="one tool that only reads"):
        Registry([Tool("write", "x")])


HINT = (
    "no call repairs it, and you cannot: tell the person that the operator of this"
    " server has to look at its log"
)


def test_a_plugin_is_loaded_when_it_is_first_used_and_no_other_is(installed):
    flipper, coins = Point("flipper", Flipper), Point("coins", Coins)
    installed(flipper, coins)
    registry = Registry()
    registry.load_entry_points("anything")
    # found, by the names of their entry points, and not loaded
    assert registry.names() == ["coins", "flipper", "skill"]
    assert (flipper.loads, coins.loads) == (0, 0)
    # a call for a path loads the package of that path
    assert run(registry.resolve("get", {"path": "flipper/look", "thing": "coin"})) == (
        "saw coin x1"
    )
    assert (flipper.loads, coins.loads) == (1, 0)
    # so does help for one of its paths, and a second use loads nothing
    assert isinstance(registry.resolve("get", {"path": "flipper/look/thing?"}), Help)
    run(registry.resolve("get", {"path": "flipper/look", "thing": "cup"}))
    assert (flipper.loads, coins.loads) == (1, 0)


@pytest.mark.parametrize(
    "ask",
    [
        lambda registry: registry.resolve("get", {"path": "?"}),
        lambda registry: registry.resolve("search", {"q": "x"}),
        lambda registry: registry.resolve("get", {"path": "skill/list"}).run(None),
        lambda registry: registry.packages,
        lambda registry: registry.skills,
        lambda registry: registry.actions(),
    ],
    ids=[
        "help for everything",
        "a search",
        "the skills",
        "packages",
        "skills",
        "actions",
    ],
)
def test_what_asks_for_everything_installed_loads_every_plugin_once(installed, ask):
    flipper, coins = Point("flipper", Flipper), Point("coins", Coins)
    installed(flipper, coins)
    registry = Registry()
    registry.load_entry_points("anything")
    ask(registry)
    ask(registry)
    assert (flipper.loads, coins.loads) == (1, 1)
    assert sorted(registry.packages) == ["coins", "flipper", "skill"]


def test_lazy_loads_report_failures_in_the_registry_current_mapping(installed):
    """A host can replace its failure log before either form of lazy loading."""
    installed(Point("one", ImportError("one")), Point("two", ImportError("two")))
    registry = Registry()
    registry.load_entry_points("anything")
    previous = registry.unavailable
    registry.unavailable = {}
    with pytest.raises(DispatchError) as error:
        registry.package("one")
    assert error.value.code == "Unavailable" and set(registry.unavailable) == {"one"}
    assert "two" not in registry.packages
    assert set(registry.unavailable) == {"one", "two"} and not previous


def test_a_plugin_that_cannot_be_loaded_answers_unavailable_and_stops_nothing(
    installed, caplog
):
    gone = Point("gone", ImportError("no module x"))
    installed(Point("flipper", Flipper), gone, Point("odd", dict))
    registry = Registry()
    registry.load_entry_points("anything")
    assert registry.unavailable == {}
    # the plugin that is in order answers, and nothing else was looked at
    assert run(registry.resolve("get", {"path": "flipper/look", "thing": "coin"})) == (
        "saw coin x1"
    )
    assert registry.unavailable == {} and gone.loads == 0
    CALLS.clear()
    # the one that cannot be imported refuses its calls, and help for them
    said = "the plugin 'gone' (gone:Plugin) cannot be loaded: no module x"
    for arguments in ({"path": "gone/look", "thing": "coin"}, {"path": "gone/?"}):
        err = refused(registry, "get", arguments)
        assert (err.code, err.message, err.hint) == (
            "Unavailable",
            "gone cannot be loaded on this server",
            HINT,
        )
    # what is wrong is kept and logged, once: it is not loaded a second time
    assert registry.unavailable == {"gone": said}
    assert caplog.messages == [said] and gone.loads == 1
    # asked for everything, the class that is no plugin is found as well
    assert sorted(registry.packages) == ["flipper", "skill"]
    assert sorted(registry.unavailable) == ["gone", "odd"]
    assert "is not a Plugin class" in registry.unavailable["odd"]
    assert registry.names() == ["flipper", "gone", "odd", "skill"]
    # help for everything lists what answers
    listed = registry.help("")
    assert "- flipper: " in listed and "gone" not in listed and "odd" not in listed
    # a package that is not installed is another matter
    err = refused(registry, "get", {"path": "nowhere/look"})
    assert (err.code, err.hint) == ("NotFound", "installed: flipper")


def test_a_plugin_whose_method_cannot_be_an_action_is_unavailable(installed):
    class Slow(Plugin):
        """Slow."""

        @action(GET)
        async def go(self, call: Any) -> str:
            """Go."""
            return ""

    CALLS.clear()
    installed(Point("slow", Slow))
    registry = Registry()
    registry.load_entry_points("anything")
    assert refused(registry, "get", {"path": "slow/go"}).code == "Unavailable"
    assert registry.unavailable == {
        "slow": "the plugin 'slow' (slow:Plugin) cannot be loaded: slow/go is `async"
        " def`; an action is a plain `def` that returns text"
    }


def test_a_plugin_tagged_for_a_tool_the_host_does_not_have_is_unavailable(installed):
    CALLS.clear()
    installed(Point("flipper", Flipper))
    registry = Registry([Tool("read", "Reads.", writes=False)])
    registry.load_entry_points("anything")
    assert refused(registry, "read", {"path": "flipper/look"}).code == "Unavailable"
    assert registry.unavailable["flipper"].startswith(
        "the plugin 'flipper' (flipper:Plugin) cannot be loaded: flipper/"
    )
    assert (
        "which this host does not have; its tools are read"
        in (registry.unavailable["flipper"])
    )
    # a class that is added by hand is looked at there and then
    with pytest.raises(ValueError, match="which this host does not have"):
        Registry([Tool("read", "Reads.", writes=False)]).register("flipper", Flipper)


def test_two_calls_at_once_load_a_plugin_once(installed):
    import threading
    import time

    class Slow(Point):
        def load(self) -> Any:
            time.sleep(0.05)
            return super().load()

    slow = Slow("flipper", Flipper)
    installed(slow)
    registry = Registry()
    registry.load_entry_points("anything")
    answers: list[str] = []

    def call() -> None:
        found = registry.resolve("get", {"path": "flipper/look", "thing": "coin"})
        answers.append(run(found))

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert answers == ["saw coin x1"] * 8 and slow.loads == 1


def test_a_plugin_error_is_a_runtime_error_that_the_package_exports():
    assert mcp_dispatch.PluginError is errors.PluginError is PluginError
    assert "PluginError" in mcp_dispatch.__all__
    assert issubclass(PluginError, RuntimeError)
    # it is no refusal of a call: nothing renders it for an assistant
    assert not issubclass(PluginError, DispatchError)


def test_looking_for_the_plugins_twice_adds_nothing(installed):
    installed(Point("coins", Coins), Point("flipper", Flipper))
    registry = Registry()
    registry.load_entry_points("anything")
    found = dict(registry.packages)
    assert sorted(found) == ["coins", "flipper", "skill"]
    registry.load_entry_points("anything")
    assert list(registry.packages) == list(found)
    assert all(registry.packages[name] is package for name, package in found.items())
    # what is new is added, what was found before is left as it is
    installed(Point("coins", Coins), Point("drawer", Drawer))
    registry.load_entry_points("anything")
    assert sorted(registry.packages) == ["coins", "drawer", "flipper", "skill"]
    assert registry.packages["coins"] is found["coins"]


def test_an_entry_point_whose_name_another_class_has_taken_stops_the_start(installed):
    installed(Point("flipper", Flipper))
    registry = Registry()
    registry.load_entry_points("anything")
    # known from the entry points alone, with no plugin loaded: it stops the start
    installed(Point("flipper", Coins, "mint:Coins"))
    with pytest.raises(PluginError) as caught:
        registry.load_entry_points("anything")
    assert str(caught.value) == (
        "the plugin 'flipper' (mint:Coins) cannot be loaded: package 'flipper'"
        " is registered already"
    )
    assert isinstance(registry.packages["flipper"].plugin, Flipper)
    # as does the name of the package that reads the skills
    installed(Point("skill", Flipper))
    with pytest.raises(PluginError, match="package 'skill' is registered already"):
        Registry().load_entry_points("anything")


def test_mixed_get_routes_schemes_aliases_and_handles_before_policy():
    from mcp_dispatch import Dispatch, Host, Outcome

    class Notes(Plugin):
        get_codes: tuple[str, ...] = ("nt",)
        get_schemes = ("ref",)

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            return id

    class Other(Notes):
        get_codes = ()
        get_schemes = ("other",)

    app = Dispatch(builtin_skills=False)
    app.add("note", Notes)
    app.add("other", Other)
    r = app.registry
    assert r.route_get({"id": "nickname"}, resolve=lambda _: "note") == [
        {"path": "note/get", "id": "nickname"}
    ]
    seen = []

    def authorize(bound: Bound) -> None:
        seen.append((bound.action.path, bound.params["id"]))
        if bound.action.path == "other/get":
            raise DispatchError("Denied", "No")

    host = Host(
        lambda tool, path: True,
        authorize,
        lambda bound: Outcome("read", bound.run(None)),
    )
    results = app.execute(GET, {"id": ["nt2", "other:s", "ref:topic"]}, host=host)
    assert [o.status for o in results] == ["read", "refused", "read"]
    assert seen == [
        ("note/get", "nt2"),
        ("other/get", "other:s"),
        ("note/get", "ref:topic"),
    ]
    with pytest.raises(ValueError, match="Duplicate"):
        r.register_get("other", codes=["nt"])
    with pytest.raises(DispatchError):
        r.route_get({"id": ["not-known"]})


def test_unified_get_scopes_routes_and_supports_custom_read_tool():
    """Hidden packages are never routing oracles and custom read tools work end-to-end."""
    from contextlib import nullcontext

    from mcp_dispatch import Dispatch, Outcome, Tool
    from mcp_dispatch._execution import local_host
    from mcp_dispatch.registry import current_get

    class Visible(Plugin):
        """Visible notes."""

        get_codes = ("nt",)
        get_schemes = ("ref",)

        @action("read")
        def get(self, call: Any, *, id: str) -> str:
            """Read a visible note."""
            scope = current_get()
            assert scope is not None and id in scope.foci
            return f"ok:{id}"

    class Hidden(Plugin):
        """Hidden secrets."""

        get_codes = ("sec",)

        @action("read")
        def get(self, call: Any, *, id: str) -> str:
            """Read a hidden secret."""
            return f"secret:{id}"

    tools = [Tool("read", "Read things.", writes=False)]
    app = Dispatch(tools, builtin_skills=False)
    app.add("note", Visible)
    app.add("secret", Hidden)
    app.registry.resolve_alias = lambda handle: (
        "secret" if handle == "alias-s" else None
    )

    host = local_host(
        lambda: nullcontext(None),
        visible=lambda t, p: not p.startswith("secret/"),
    )
    res = app.execute("read", {"id": ["nt1", "ref:abc"]}, host=host)
    assert [(o.status, o.payload) for o in res] == [
        ("read", "ok:nt1"),
        ("read", "ok:ref:abc"),
    ]
    # Hidden prefix and hidden alias return the exact same error as an unknown id.
    (r_prefix,) = app.execute("read", {"id": "sec99"}, host=host)
    (r_alias,) = app.execute("read", {"id": "alias-s"}, host=host)
    (r_unknown,) = app.execute("read", {"id": "nope99"}, host=host)
    assert r_prefix.payload == r_alias.payload == r_unknown.payload
    assert 'next: read {"path":"?"}' in str(r_prefix.payload)
    assert isinstance(r_prefix, Outcome)


def test_qualified_get_with_id_list_gives_canonical_calls_hint():
    """Passing a list to a scalar qualified get action hints the canonical calls batch."""

    class Books(Plugin):
        """Books."""

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            """Get one book."""
            return id

        @action(GET)
        def many(self, call: Any, *, id: list[str]) -> str:
            """Get many books."""
            return ",".join(id)

    reg = Registry(builtin_skills=False)
    reg.register("book", Books)
    CALLS.clear()
    err = refused(reg, GET, {"path": "book/get", "id": ["b1", "b2"]})
    assert err.code == "BadInput"
    assert (
        'next: send one call per id: get {"calls": [{"path": "book/get", "id": "b1"},'
        ' {"path": "book/get", "id": "b2"}]}'
    ) in err.render()
    # Actions that declare list[str] continue to accept lists directly.
    bound = reg.resolve(GET, {"path": "book/many", "id": ["b1", "b2"]})
    assert isinstance(bound, Bound) and bound.run(None) == "b1,b2"


def test_non_searchable_installed_package_hint_and_availability_and_help_limit():
    """Search on a non-searchable package points to its help; availability and help_limit apply."""
    from mcp_dispatch._tags import STANDARD_DESCRIPTIONS

    class Calc(Plugin):
        """Calculator."""

        @action(GET)
        def eval(self, call: Any, *, expr: str) -> str:
            """Evaluate."""
            return expr

    reg = Registry(builtin_skills=False)
    reg.register("calc", Calc)
    CALLS.clear()
    err = refused(reg, "search", {"q": "2+2", "t": "calc"})
    assert err.code == "NotFound" and err.message == "calc has no search of its own"
    assert 'get {"path": "calc/?"} lists its calls (read actions: calc/eval)' in str(
        err.hint
    )

    reg.availability = lambda: {"calc": "maintenance"}
    root_help = reg.help("")
    assert "- calc: Calculator. (unavailable: maintenance)" in root_help
    assert "writes are checked first and stop at the first failure" in root_help
    assert (
        "every call is checked before any write starts" in STANDARD_DESCRIPTIONS[CREATE]
    )
    assert "each runs on its own" in STANDARD_DESCRIPTIONS[GET]

    reg.help_limit = 30
    capped = reg.help("")
    assert len(capped) == 30 and capped.endswith("…")

    for bad in ("///calc///?", "/calc/?", "calc//eval?", "search/?"):
        err = refused(reg, GET, {"path": bad})
        assert err.code == "BadInput", bad


def test_dispatch_error_format_and_multi_searcher_isolation():
    """DispatchError.format supports custom labels and together() isolates provider errors."""
    err = DispatchError("NotFound", "missing", hint="try again")
    assert err.render() == "[error:NotFound] missing\nnext: try again"
    assert err.format(hint_label="hint") == "[error:NotFound] missing\nhint: try again"

    class Good(Plugin):
        """Good searcher returning structured data."""

        @searches()
        def find(self, call: Any, *, q: str) -> dict[str, str]:
            """Find."""
            return {"q": q}

    class Bad(Plugin):
        """Failing searcher."""

        @searches()
        def find(self, call: Any, *, q: str) -> str:
            """Find."""
            raise RuntimeError("boom")

    reg = Registry(builtin_skills=False)
    reg.register("good", Good)
    reg.register("bad", Bad)
    bound = reg.resolve("search", {"q": "hello"})
    assert isinstance(bound, Bound)
    out = bound.run(None)
    assert '[good]\n{"q": "hello"}' in out
    assert "[bad]\n[error:Unavailable] bad search is unavailable" in out


def test_failed_get_prefix_registration_atomic_backcompat_hints_and_fallback(
    tmp_path, monkeypatch
):
    """Failed get_codes leaves no files; label/failed/report work; hints scoped; Registry falls back to words."""
    import sys

    from mcp_dispatch import PackageFiles
    from mcp_dispatch._scope import scoped
    from mcp_dispatch.registry import failed, label, report

    # P1.12: failed get_codes registration must not publish package files.
    fdir = tmp_path / "f"
    fdir.mkdir()
    (fdir / "a.txt").write_text("hi", encoding="utf-8")

    class BadPrefix(Plugin):
        """Bad prefix with files."""

        get_codes = ("BAD!",)
        package_files = PackageFiles(fdir)

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            """Read."""
            return id

    reg = Registry(builtin_skills=False)
    with pytest.raises(ValueError, match="Invalid get prefix"):
        reg.register("badp", BadPrefix)
    assert reg.files.names() == ()

    # P1.18: back-compat label, failed, report.
    assert label({"path": "a/b"}) == "a/b"
    assert label({}, "search") == "search"
    assert failed("[error:BadInput] x") and not failed("ok")
    rep = report([("a/b", "ok"), ("c/d", "[error:NotFound] gone")])
    assert "2 calls, each on its own: 1 ok, 1 failed (2)." in rep

    # P2.4 & P2.5: id-list hint only on id error; non-search hint omitted when read_tool hidden.
    class Shelf(Plugin):
        """Shelf without search."""

        @action(GET)
        def show(self, call: Any, *, id: list[str], title: str) -> str:
            """Show."""
            return title

    reg.register("shelf", Shelf)
    with pytest.raises(DispatchError) as exc_info:
        reg.resolve(GET, {"path": "shelf/show", "id": ["1", "2"]})
    assert "calls" not in (exc_info.value.hint or "")

    view = scoped(reg, lambda t, p: t != GET)
    with pytest.raises(DispatchError) as ns_exc:
        view.resolve("search", {"q": "x", "t": "shelf"})
    assert ns_exc.value.hint is None

    # P2.8: Registry() falls back to words when fastembed is absent.
    monkeypatch.setitem(sys.modules, "fastembed", None)
    fallback_reg = Registry(builtin_skills=False)
    assert fallback_reg.index.by == "words"


def test_register_snapshots_get_codes_once_and_logs_meaning_fallback(
    tmp_path, monkeypatch, caplog
):
    """register() snapshots get_codes/get_schemes once; Registry logs warning on meaning->words fallback."""
    import logging
    import sys

    from mcp_dispatch import PackageFiles

    fdir = tmp_path / "snap"
    fdir.mkdir()
    (fdir / "f.txt").write_text("x", encoding="utf-8")
    calls = 0

    class FlakyPrefix(Plugin):
        """Returns valid codes once, then invalid codes if re-read."""

        package_files = PackageFiles(fdir)

        @property
        def get_codes(self):  # type: ignore[override]
            nonlocal calls
            calls += 1
            return ("fp",) if calls == 1 else ("BAD!",)

        @action(GET)
        def get(self, call: Any, *, id: str) -> str:
            """Read."""
            return id

    reg = Registry(builtin_skills=False)
    reg.register("flaky", FlakyPrefix)
    assert calls == 1 and reg.route_get({"id": "fp1"}) == [
        {"id": "fp1", "path": "flaky/get"}
    ]

    monkeypatch.setitem(sys.modules, "fastembed", None)
    with caplog.at_level(logging.WARNING, logger="mcp_dispatch"):
        fb = Registry(builtin_skills=False, skill_search="meaning")
    assert fb.index.by == "words"
    assert any("falling back to 'words'" in r.message for r in caplog.records)
