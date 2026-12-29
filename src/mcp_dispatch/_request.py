"""Recognize a flat request declaration and read Pydantic input metadata."""

from __future__ import annotations

import datetime as dt
import inspect
import json
import math
import typing
from collections.abc import Mapping, Sequence
from dataclasses import is_dataclass
from decimal import Decimal
from enum import Enum
from types import NoneType, UnionType
from typing import Any, TypeAliasType, Union, get_args, get_origin
from uuid import UUID

import typing_extensions
from pydantic import BaseModel, TypeAdapter
from pydantic.fields import FieldInfo

_OK = (
    NoneType,
    bool,
    int,
    float,
    str,
    bytes,
    Decimal,
    UUID,
    dt.date,
    dt.time,
    dt.timedelta,
)
_CONTAINERS = (dict, list, tuple, set, frozenset, Mapping)
_SEQ = (*_CONTAINERS, Sequence)
_WRAPPERS = tuple(
    dict.fromkeys(
        w
        for mod in (typing, typing_extensions)
        for name in ("Annotated", "Required", "NotRequired", "ReadOnly")
        if (w := getattr(mod, name, None)) is not None
    )
)


def not_finite(v: Any) -> bool:
    """Whether a default holds inf or nan, which JSON cannot say."""
    if isinstance(v, float):
        return not math.isfinite(v)
    if isinstance(v, Mapping):
        return any(map(not_finite, v.values()))
    return isinstance(v, (list, tuple, set, frozenset)) and any(map(not_finite, v))


def _is_typeddict(cls: type[Any]) -> bool:
    return typing.is_typeddict(cls) or typing_extensions.is_typeddict(cls)


def _check_cls(where: str, cls: type[Any], seen: set[Any]) -> None:
    if cls in seen:
        return
    if _is_typeddict(cls) or is_dataclass(cls):
        seen.add(cls)
        for h in typing.get_type_hints(cls, include_extras=True).values():
            check_freezable(where, h, seen)
        return
    if issubclass(cls, (_OK, Enum, *_CONTAINERS)) or cls is Sequence:
        return
    seen.add(cls)
    if issubclass(cls, BaseModel):
        for f in cls.model_fields.values():
            check_freezable(where, f.rebuild_annotation(), seen)
    else:
        raise TypeError(f"{where}: {cls!r} cannot be frozen; use a JSON value type")


def _unwrap(ann: Any, seen: set[Any]) -> tuple[Any, bool]:
    while True:
        if hasattr(ann, "__supertype__"):
            if ann in seen:
                return None, True
            seen.add(ann)
            ann = ann.__supertype__
        elif isinstance(ann, TypeAliasType):
            if ann in seen:
                return None, True
            seen.add(ann)
            ann = ann.__value__
        else:
            return ann, False


def _is_container(orig: Any) -> bool:
    return orig in (Union, UnionType, Sequence) or (
        isinstance(orig, type) and issubclass(orig, _CONTAINERS)
    )


def check_freezable(where: str, ann: Any, seen: set[Any] | None = None) -> None:
    """Reject types that pass JSON schema generation but fail policy freezing."""
    seen = set() if seen is None else seen
    ann, cycle = _unwrap(ann, seen)
    orig = get_origin(ann)
    if cycle or ann in (Any, object, None, Ellipsis) or orig is typing.Literal:
        return
    if orig in _WRAPPERS:
        return check_freezable(where, get_args(ann)[0], seen)
    if _is_container(orig):
        for arg in get_args(ann):
            check_freezable(where, arg, seen)
    elif isinstance(ann, type):
        _check_cls(where, ann, seen)
    elif orig is not None:
        raise TypeError(f"{where}: {ann!r} cannot be frozen for policy checks")


def _model(hint: object) -> bool:
    return isinstance(hint, type) and issubclass(hint, BaseModel)


def _declares_request(p: inspect.Parameter, hint: object) -> bool:
    if p.kind is p.KEYWORD_ONLY:
        return p.name == "request" and _model(hint)
    return p.name == "request" or (p.name != "call" and _model(hint))


def model_for(
    where: str,
    parameters: list[inspect.Parameter],
    hints: dict[str, Any],
) -> type[BaseModel] | None:
    """A request follows the call and takes the place of all caller keywords."""
    if not any(_declares_request(p, hints.get(p.name)) for p in parameters):
        return None
    if [p.name for p in parameters] != ["call", "request"] or any(
        p.kind not in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
        or p.default is not p.empty
        for p in parameters
    ):
        raise TypeError(f"{where}: use (call, request: Model) without other inputs")
    model = hints.get("request")
    if not isinstance(model, type) or not issubclass(model, BaseModel):
        raise TypeError(f"{where}: annotate request with a Pydantic BaseModel")
    if model is BaseModel or model.__pydantic_root_model__ or not model.model_fields:
        raise TypeError(f"{where}: use a request model with named fields")
    return model


def describe(where: str, info: FieldInfo) -> tuple[TypeAdapter[Any], Any, str]:
    """Describe fields without calling defaults or invoking any validators."""
    if info.validation_alias is not None or info.alias is not None:
        raise TypeError(f"{where}: use the field name without an input alias")
    if info.default_factory is not None:
        raise TypeError(f"{where}: use a JSON default instead of a default factory")
    default = inspect.Parameter.empty
    annotation = info.rebuild_annotation()
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(annotation)
        adapter.json_schema()
        if not info.is_required():
            if not_finite(info.default):
                raise ValueError("inf and nan are not JSON")
            default = adapter.dump_python(info.default, mode="json", warnings=False)
            json.dumps(default, allow_nan=False)
        examples = [json.dumps(v, allow_nan=False) for v in info.examples or ()]
    except (TypeError, ValueError, RuntimeError) as exc:
        raise TypeError(
            f"{where}: use a field with a JSON schema, JSON default and JSON examples"
        ) from exc
    check_freezable(where, annotation)
    text = (info.description or "").strip()
    if text and examples:
        text += " e.g. " + ", ".join(examples)
    return adapter, default, text
