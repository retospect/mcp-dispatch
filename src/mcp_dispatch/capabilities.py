"""Discover one-off functions in a module and run or submit them by name.

The host chooses the module, authorizes requests and handles submission.
Importing a declaration registers nothing outside its defining function.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any

__all__ = ["Capability", "capability", "discover"]

_Object = dict[str, Any]
_Function = Callable[[_Object], _Object]
_TAG = "__dispatch_capability__"


def _plain(value: object) -> bool:
    """Reject implicit conversions such as integer keys and tuples."""
    if type(value) is dict:
        return all(type(k) is str and _plain(v) for k, v in value.items())
    if type(value) is list:
        return all(_plain(v) for v in value)
    return value is None or type(value) in (str, bool, int, float)


def _object(value: object, part: str) -> _Object:
    """Cross the same UTF-8 JSON boundary on both paths, including locally."""
    try:
        if type(value) is dict and _plain(value):
            wire = json.dumps(value, allow_nan=False, ensure_ascii=False).encode(
                "utf-8"
            )
            result: _Object = json.loads(wire)
            return result
    except (ValueError, RecursionError):
        pass
    raise ValueError(
        f"Pass one JSON object for the {part} with string keys, finite numbers "
        "and UTF-8 text"
    )


@dataclass(frozen=True)
class Capability:
    """A named function found by ``discover``."""

    name: str
    _function: _Function = field(repr=False)

    def run(self, payload: _Object) -> _Object:
        """Call the function once and return a detached JSON result."""
        return _object(self._function(_object(payload, "payload")), "result")

    def send(
        self, payload: _Object, submit: Callable[[str, _Object], _Object]
    ) -> _Object:
        """Give the name and payload to the host once and return its JSON receipt."""
        return _object(submit(self.name, _object(payload, "payload")), "receipt")


def capability(name: str) -> Callable[[_Function], _Function]:
    """Mark a synchronous function that takes one JSON object and returns one."""
    if type(name) is not str or not name or not name.isprintable() or " " in name:
        raise ValueError("Give the capability a nonempty name without whitespace")

    def declare(fn: _Function) -> _Function:
        if (
            not inspect.isfunction(fn)
            or inspect.iscoroutinefunction(fn)
            or inspect.isgeneratorfunction(fn)
            or inspect.isasyncgenfunction(fn)
        ):
            raise TypeError(f"Declare {name} with a plain synchronous function")
        params = list(inspect.signature(fn).parameters.values())
        if len(params) != 1 or params[0].kind not in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            raise TypeError(f"Give {name} one positional parameter for the payload")
        if hasattr(fn, _TAG):
            raise ValueError(f"Declare {fn.__name__} as a capability only once")
        setattr(fn, _TAG, name)
        return fn

    return declare


def discover(module: ModuleType) -> dict[str, Capability]:
    """Reflect declarations defined here, excluding imports and rejecting duplicates."""
    if not inspect.ismodule(module):
        raise TypeError("Pass the module that defines the capabilities")
    found = {}
    for fn in vars(module).values():
        if not inspect.isfunction(fn) or fn.__module__ != module.__name__:
            continue
        name = getattr(fn, _TAG, None)
        if name is None:
            continue
        if name in found:
            raise ValueError(
                f"Give each capability in {module.__name__} a unique name: {name}"
            )
        found[name] = Capability(name, fn)
    return found
