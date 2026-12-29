"""Own each validated call and expose only a read-only view to host policy."""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date, time, timedelta
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Any
from uuid import UUID

from pydantic import BaseModel

from mcp_dispatch import _binding
from mcp_dispatch._reflection import _REQUIRED, Action, Param
from mcp_dispatch._tags import Tool
from mcp_dispatch.errors import BAD_INPUT, UNAVAILABLE, DispatchError

log = logging.getLogger("mcp_dispatch")


def _freeze(value: Any) -> Any:
    """Copy containers all the way down, including nested validated models."""
    if isinstance(value, BaseModel):
        data = {key: getattr(value, key) for key in type(value).model_fields}
        if value.model_extra:
            data.update(value.model_extra)
        value = data
    elif is_dataclass(value) and not isinstance(value, type):
        value = {f.name: getattr(value, f.name) for f in fields(value)}
    if isinstance(value, Mapping):
        return MappingProxyType({_freeze(k): _freeze(v) for k, v in value.items()})
    if isinstance(value, list | tuple):
        return tuple(_freeze(v) for v in value)
    if isinstance(value, set | frozenset):
        return frozenset(_freeze(v) for v in value)
    if isinstance(value, Enum):
        return _freeze(value.value)
    if value is None or isinstance(
        value, (str, bytes, int, float, Decimal, UUID, date, time, timedelta)
    ):
        return value
    raise DispatchError(BAD_INPUT, f"Use a JSON value, got {type(value).__name__}.")


@dataclass(frozen=True)
class Operation:
    """A captured handler, its tool and private validated arguments."""

    action: Action
    tool: Tool
    values: dict[str, Any] | BaseModel
    repairs: tuple[str, ...]
    beside: Callable[..., str] | None

    def view(self) -> Mapping[str, Any]:
        if isinstance(self.values, BaseModel):
            frozen: Mapping[str, Any] = _freeze(self.values)
            return frozen
        return MappingProxyType({k: _freeze(v) for k, v in self.values.items()})

    def invoke(self, call: Any) -> object:
        positional = _binding.handed(self.action, call)
        if isinstance(self.values, BaseModel):
            return self.action.fn(*positional, self.values)
        return self.action.fn(*positional, **deepcopy(self.values))


def _with_defaults(
    fn: Callable[..., Any], params: tuple[Param, ...], values: dict[str, Any]
) -> dict[str, Any]:
    out = dict(values)
    sig: Mapping[str, inspect.Parameter]
    try:
        sig = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        sig = {}
    for p in params:
        if p.name in out or p.required:
            continue
        sp = sig.get(p.name)
        if sp is not None and sp.default is not inspect.Parameter.empty:
            raw = sp.default
        else:
            raw = p.default if p.raw_default is _REQUIRED else p.raw_default
        out[p.name] = deepcopy(raw)
    return out


def prepare(
    action: Action,
    args: Mapping[str, Any],
    tool: Tool,
    beside: Callable[..., str] | None,
) -> Operation:
    """Resolve the current module function or bound method exactly once."""
    captured = replace(action, fn=action.function(), owner=None)
    values, repairs = _binding.arguments(captured, deepcopy(dict(args)))
    if isinstance(values, dict):
        values = _with_defaults(captured.fn, captured.params, values)
    return Operation(captured, tool, values, repairs, beside)


def text(action: Action, result: object) -> str:
    """Text-only callers still require a string from each action."""
    if not isinstance(result, str):
        raise TypeError(f"{action.path} returned {type(result).__name__}")
    return result


def _one_search(one: Operation, call: Any) -> tuple[str | None, DispatchError | None]:
    if one.beside is not None and isinstance(one.values, dict):
        return one.beside(**one.values) or None, None
    try:
        res = one.invoke(call)
        return res if isinstance(res, str) else json.dumps(
            res, ensure_ascii=False
        ), None
    except DispatchError as exc:
        return None, exc
    except Exception:
        log.exception("Search provider %s failed", one.action.package)
        msg = f"{one.action.package} search is unavailable; results are incomplete"
        return None, DispatchError(UNAVAILABLE, msg)


def together(operations: tuple[Operation, ...], call: Any) -> str:
    """Score optional guides at execution, isolating per-provider failures."""
    answers, errors = [], []
    for one in operations:
        said, exc = _one_search(one, call)
        if exc is not None:
            errors.append((one.action.package, exc))
        elif said is not None:
            answers.append((one.action.package, said))
    if not answers and errors:
        raise errors[0][1]
    combined = [*answers, *((pkg, err.render()) for pkg, err in errors)]
    if len(combined) == 1:
        return combined[0][1]
    return "\n\n".join(f"[{pkg}]\n{said}" for pkg, said in combined)
