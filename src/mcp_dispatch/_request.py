"""Recognize a flat request declaration and read Pydantic input metadata."""

from __future__ import annotations

import inspect
import json
from typing import Any

from pydantic import BaseModel, TypeAdapter
from pydantic.fields import FieldInfo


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
    try:
        adapter: TypeAdapter[Any] = TypeAdapter(info.rebuild_annotation())
        adapter.json_schema()
        if not info.is_required():
            default = json.loads(json.dumps(info.default, allow_nan=False))
        examples = [json.dumps(v, allow_nan=False) for v in info.examples or ()]
    except (TypeError, ValueError, RuntimeError) as exc:
        raise TypeError(
            f"{where}: use a field with a JSON schema, JSON default and JSON examples"
        ) from exc
    text = (info.description or "").strip()
    if text and examples:
        text += " e.g. " + ", ".join(examples)
    return adapter, default, text
