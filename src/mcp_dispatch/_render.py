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


def _payload(value: object) -> tuple[str, object]:
    if isinstance(value, str):
        return value, value
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return text, json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return "[payload unavailable as JSON]", None


def _decision(index: int, result: Outcome) -> str:
    fields = [f"[{index}] {result.status}"]
    for key, value in (("receipt", result.receipt), ("error", result.error)):
        if value is not None:
            fields.append(f"{key}={json.dumps(value)}")
    fields.append(f"retry={result.retry}")
    return " ".join(fields)


def _shorten(text: str, limit: int, *, read_index: int | None) -> str:
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return data.decode()
    if limit < 3:
        return ""
    prefix = ""
    if read_index is not None:
        hint = (
            "Request this read separately."
            if len(data) <= _DISPLAY_BYTES
            else "Request a smaller result."
        )
        notice = f"[Incomplete read {read_index}. {hint}]\n"
        if len(notice.encode()) + 3 <= limit:
            prefix = notice
    available = limit - len(prefix.encode()) - 3
    return prefix + data[:available].decode("utf-8", "ignore") + "…"


def render(results: list[Outcome]) -> Display:
    """Reserve every decision and receipt before sharing space among payloads."""
    many = len(results) > 1
    decisions = [
        _decision(i, result) if many or result.status != "read" else ""
        for i, result in enumerate(results, 1)
    ]
    reserved = sum(len(d.encode()) + bool(d) for d in decisions)
    left = max(0, _DISPLAY_BYTES - reserved - 2 * (len(results) - 1))
    payloads = [_payload(result.payload) for result in results]
    sizes = [len(text.encode("utf-8", "replace")) for text, _ in payloads]
    # Give short replies just what they need before sharing the rest. The
    # order of calls must not cut off a reply when the whole batch fits.
    for i, index in enumerate(sorted(range(len(sizes)), key=sizes.__getitem__)):
        sizes[index] = min(sizes[index], left // (len(sizes) - i))
        left -= sizes[index]
    items, parts = [], []
    for i, (decision, result) in enumerate(zip(decisions, results, strict=True)):
        text, payload = payloads[i]
        read_index = i + 1 if many and result.status == "read" else None
        shown = _shorten(text, sizes[i], read_index=read_index)
        fields = (decision, shown) if many else (shown, decision)
        parts.append("\n".join(filter(None, fields)))
        items.append(
            {
                "status": result.status,
                "payload": payload if text == shown else shown,
                "error": result.error,
                "receipt": result.receipt,
                "retry": result.retry,
            }
        )
    success = all(r.status in ("read", "committed") for r in results)
    return Display("\n\n".join(parts), items, success)
