import sys
from types import ModuleType
from typing import Any
from unittest.mock import Mock

import pytest

from mcp_dispatch.capabilities import Capability, capability, discover


@capability("labels.add")
def add_label(payload: dict[str, Any]) -> dict[str, Any]:
    payload["labels"].append("café")
    return payload


def _found() -> Capability:
    return discover(sys.modules[__name__])["labels.add"]


def test_discovery_finds_local_declarations_without_invoking_them():
    """Only tagged functions defined in the selected module are visible."""
    here = sys.modules[__name__]
    assert list(discover(here)) == ["labels.add"]
    assert _found().name == "labels.add"
    other = ModuleType("other")
    vars(other)["imported"] = add_label
    assert discover(other) == {}
    with pytest.raises(TypeError, match="module"):
        discover("package")


def test_local_and_submitted_calls_round_trip_independent_objects():
    """A host gets a detached request and can resolve it again by name."""
    task = _found()
    payload = {"labels": ["α"], "values": [False, True, 0, 3.5, None, {"x": "📚"}]}
    local = task.run(payload)
    assert local == {**payload, "labels": ["α", "café"]}
    assert payload["labels"] == ["α"]
    submit = Mock(return_value={"job": {"id": 7}})
    receipt = task.send(payload, submit)
    submit.assert_called_once_with("labels.add", payload)
    name, message = submit.call_args.args
    assert discover(sys.modules[__name__])[name].run(message) == local
    message["labels"].clear()
    assert payload["labels"] == ["α"]
    assert receipt == {"job": {"id": 7}}
    receipt["job"].clear()
    assert submit.return_value["job"] == {"id": 7}


@pytest.mark.parametrize(
    "bad",
    [
        [],
        None,
        {1: "not a string"},
        {"inner": [{False: 1}]},
        {"pair": (1, 2)},
        {"bytes": b"bytes"},
        {"text": "\ud800"},
        {"number": float("nan")},
        {"number": -float("inf")},
    ],
)
def test_invalid_payloads_never_reach_the_function_or_the_host(bad):
    """Reject implicit conversions and non-JSON values before either call."""
    task = _found()
    submit = Mock()
    with pytest.raises(ValueError, match="payload"):
        task.run(bad)
    with pytest.raises(ValueError, match="payload"):
        task.send(bad, submit)
    submit.assert_not_called()


def test_cycles_are_rejected_and_callback_errors_are_not_retried():
    """A cycle fails validation and a send failure propagates once."""
    payload: dict[str, Any] = {}
    payload["loop"] = payload
    with pytest.raises(ValueError, match="payload"):
        _found().run(payload)
    submit = Mock(side_effect=TimeoutError)
    with pytest.raises(TimeoutError):
        _found().send({}, submit)
    submit.assert_called_once_with("labels.add", {})


def test_bad_results_and_receipts_are_rejected_after_a_single_call():
    """Both local output and host receipts must be JSON objects."""

    @capability("broken")
    def broken(payload):
        return {"value": float("inf")}

    module = ModuleType(__name__)
    vars(module)["broken"] = broken
    with pytest.raises(ValueError, match="result"):
        discover(module)["broken"].run({})
    submit = Mock(return_value=["wrong"])
    with pytest.raises(ValueError, match="receipt"):
        _found().send({}, submit)
    submit.assert_called_once_with("labels.add", {})


def test_a_declaration_and_a_public_name_are_each_unique():
    """A second tag or conflicting declaration cannot replace the first."""

    @capability("labels.add")
    def second(payload):
        return payload

    module = ModuleType(__name__)
    vars(module).update(first=add_label, second=second)
    with pytest.raises(ValueError, match=r"labels\.add"):
        discover(module)
    with pytest.raises(ValueError, match="only once"):
        capability("another")(second)


@pytest.mark.parametrize("name", ["", "two words", "a\n", 7])
def test_names_are_printable_and_have_no_whitespace(name):
    """Reject empty, non-string and multi-word names at declaration time."""
    with pytest.raises(ValueError, match="name"):
        capability(name)


def test_a_capability_is_a_synchronous_function():
    """Coroutines, generators and callable objects are invalid declarations."""

    async def later(payload):
        return payload

    def generate(payload):
        yield payload

    for fn in (later, generate, Mock()):
        with pytest.raises(TypeError, match="synchronous"):
            capability("a")(fn)


@pytest.mark.parametrize(
    "wrong_shape",
    [lambda: {}, lambda a, b: {}, lambda *, only: {}, lambda *args: {}],
)
def test_a_capability_must_accept_exactly_one_positional_payload(wrong_shape):
    """Reject missing, extra, keyword-only and variadic parameters."""
    with pytest.raises(TypeError, match="one positional"):
        capability("a")(wrong_shape)
