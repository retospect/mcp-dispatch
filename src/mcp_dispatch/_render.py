"""Render ordered outcomes without inferring their meaning from the payload."""

import json
from dataclasses import dataclass
from typing import Any

from mcp_dispatch._execution import Outcome

_DISPLAY_BYTES = 24_000


@dataclass(frozen=True)
class Display:
    text: str
    items: list[dict[str, Any]]
    success: bool


def _clean_str(text: str) -> str:
    return text.encode("utf-8", "replace").decode("utf-8")


def _payload(value: object) -> tuple[str, object]:
    if isinstance(value, str):
        clean = _clean_str(value)
        return clean, clean
    try:
        text = _clean_str(json.dumps(value, ensure_ascii=False, allow_nan=False))
        return text, json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return "[payload unavailable as JSON]", None


def _decision(index: int, result: Outcome) -> str:
    fields = [f"[{index}] {result.status}"]
    for key, value in (("receipt", result.receipt), ("error", result.error)):
        if value is not None:
            fields.append(f"{key}={json.dumps(_clean_str(value))}")
    fields.append(f"retry={result.retry}")
    return " ".join(fields)


def _shorten(
    text: str,
    limit: int,
    *,
    read_index: int | None,
    many: bool = True,
    budget: int | None = None,
) -> str:
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return data.decode()
    if limit < 3:
        return ""
    prefix = ""
    if read_index is not None:
        cap = _DISPLAY_BYTES if budget is None else budget
        more = many and len(data) <= cap
        hint = "Request this read separately." if more else "Request a smaller result."
        notice = f"[Incomplete read{f' {read_index}' if many else ''}. {hint}]\n"
        if len(notice.encode()) + 3 <= limit:
            prefix = notice
    return (
        prefix
        + data[: limit - len(prefix.encode()) - 3].decode("utf-8", "ignore")
        + "…"
    )


def render(results: list[Outcome], *, budget: int | None = None) -> Display:
    """Reserve every decision and receipt before sharing space among payloads."""
    cap = _DISPLAY_BYTES if budget is None else budget
    if cap < 0:
        raise ValueError(f"budget must be non-negative, got {cap!r}")
    many = len(results) > 1
    decisions = [
        _decision(i, result) if many or result.status != "read" else ""
        for i, result in enumerate(results, 1)
    ]
    reserved = sum(len(d.encode()) + bool(d) for d in decisions)
    left = max(0, cap - reserved - 2 * (len(results) - 1))
    payloads = [_payload(result.payload) for result in results]
    raw_sizes = [len(text.encode("utf-8", "replace")) for text, _ in payloads]
    sizes = list(raw_sizes)
    # Give short replies just what they need before sharing the rest.
    for i, index in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        sizes[index] = min(sizes[index], left // (len(sizes) - i))
        left -= sizes[index]
    items, parts = [], []
    for i, (decision, result) in enumerate(zip(decisions, results, strict=True)):
        text, payload = payloads[i]
        read_index = i + 1 if result.status == "read" else None
        shown = _shorten(text, sizes[i], read_index=read_index, many=many, budget=cap)
        truncated = raw_sizes[i] > sizes[i]
        fields = (decision, shown) if many else (shown, decision)
        parts.append("\n".join(filter(None, fields)))
        items.append(
            {
                "status": result.status,
                "payload": payload if not truncated else shown,
                "error": _clean_str(result.error) if result.error else result.error,
                "receipt": (
                    _clean_str(result.receipt) if result.receipt else result.receipt
                ),
                "retry": result.retry,
                "truncated": truncated,
            }
        )
    success = all(r.status in ("read", "committed") for r in results)
    return Display("\n\n".join(parts), items, success)
