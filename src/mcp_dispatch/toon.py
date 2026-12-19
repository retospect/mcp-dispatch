"""TOON (Token-Oriented Object Notation) serialiser and deserialiser.

Emits the flat homogeneous-rows tabular form::

    {col1<TAB>col2<TAB>col3}
    val1<TAB>val2<TAB>val3
    val1<TAB>val2<TAB>val3

The header line is wrapped in ``{...}`` so an assistant or diff can locate it
without surrounding context; :func:`load` strips the braces on read (and
accepts bare headers too).

The dump rules target an LLM audience rather than strict RFC 4180
round-trippability:

* A cell never carries a tab or a line break. Each is written as a visible
  escape — ``\\t``, ``\\n``, ``\\r``, ``\\v``, ``\\f`` and ``\\uXXXX`` for
  the remaining ``str.splitlines`` breaks (:data:`_CELL_ESCAPES`) — so a cell
  cannot fake a row or shift a column.
* A backslash already in a cell is **not** doubled: call recipes and LaTeX
  commands reach the reader verbatim. The trade is that :func:`load` reads a
  stored literal ``\\n`` as a line break.
* A cell is wrapped in ``"..."`` only when it contains the separator (after
  escaping, only possible for a non-tab ``sep``).
* Bare double quotes inside cells pass through verbatim to avoid unnecessary
  token overhead.
* All-empty rows emit as empty strings rather than being force-quoted.

``None`` renders as the empty string, booleans as ``true``/``false``, and
floats via ``repr``. Standard library only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

# Characters that require quoting when ``escape=False`` is used; ``sep`` is
# checked separately at runtime. Bare ``"`` is intentionally not a trigger.
_QUOTE_TRIGGERS_FIXED = ("\n", "\r")

#: Tab plus every line break ``str.splitlines`` honours -> visible escape.
_CELL_ESCAPES = {
    "\t": "\\t",
    "\n": "\\n",
    "\r": "\\r",
    "\v": "\\v",
    "\f": "\\f",
    "\x1c": "\\u001c",
    "\x1d": "\\u001d",
    "\x1e": "\\u001e",
    "\x85": "\\u0085",
    "\u2028": "\\u2028",
    "\u2029": "\\u2029",
}
_CELL_ESCAPE_TABLE = str.maketrans(_CELL_ESCAPES)
_CELL_UNESCAPES = {v: k for k, v in _CELL_ESCAPES.items()}
_CELL_UNESCAPE_RE = re.compile("|".join(re.escape(e) for e in _CELL_UNESCAPES))

_HEADER_OPEN = "{"
_HEADER_CLOSE = "}"


def escape_cell(text: str) -> str:
    """Replace every row- or column-breaking character in *text* with its
    visible escape."""
    return text.translate(_CELL_ESCAPE_TABLE)


def unescape_cell(text: str) -> str:
    """Reverse :func:`escape_cell`. A stored literal backslash escape comes
    back as the corresponding control character."""
    return _CELL_UNESCAPE_RE.sub(lambda m: _CELL_UNESCAPES[m.group()], text)


def dump(
    data: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    *,
    sep: str = "\t",
    schema: Sequence[str] | None = None,
) -> str:
    """Serialise *data* as a TOON document with no trailing newline.

    *data* is either a list of row mappings or a single mapping (treated as a
    1-row table). *sep* sets the column delimiter (default tab). When *schema*
    is supplied, columns emit in that order, unlisted keys are dropped, and
    missing keys render as empty cells; otherwise keys union across rows in
    first-seen order.
    """
    if isinstance(data, Mapping):
        rows: list[Mapping[str, Any]] = [data]
    elif isinstance(data, list):
        for i, row in enumerate(data):
            if not isinstance(row, Mapping):
                raise TypeError(
                    f"toon.dump: rows must be mappings; "
                    f"got {type(row).__name__} at index {i}"
                )
        rows = data
    else:
        raise TypeError(
            f"toon.dump: expected list of mappings or a single mapping; "
            f"got {type(data).__name__}"
        )

    columns = _resolve_columns(rows, schema)
    if not rows:
        return _braced_header(columns, sep) if columns else ""

    header_line = _braced_header(columns, sep)
    body_lines = [
        sep.join(_encode_cell(row.get(c), sep) for c in columns) for row in rows
    ]
    return "\n".join([header_line, *body_lines])


def _braced_header(columns: Sequence[str], sep: str) -> str:
    return (
        _HEADER_OPEN + sep.join(_encode_cell(c, sep) for c in columns) + _HEADER_CLOSE
    )


def load(text: str, *, sep: str = "\t") -> list[dict[str, str]]:
    """Parse a TOON document back to a list of string-valued dicts.

    *sep* sets the column delimiter (default tab). Tolerates ``\\r\\n`` line
    endings, trailing blank lines, and either braced ``{...}`` or bare header
    lines. Returns ``[]`` for empty, whitespace-only, or header-only input.
    """
    if not text or not text.strip():
        return []

    records = [[unescape_cell(c) for c in rec] for rec in _tokenise(text, sep=sep)]
    if not records:
        return []

    header = list(records[0])
    if header:
        if header[0].startswith(_HEADER_OPEN):
            header[0] = header[0][len(_HEADER_OPEN) :]
        if header[-1].endswith(_HEADER_CLOSE):
            header[-1] = header[-1][: -len(_HEADER_CLOSE)]
    rows = records[1:]
    if not rows:
        return []

    return [
        {header[i]: row[i] if i < len(row) else "" for i in range(len(header))}
        for row in rows
    ]


def _resolve_columns(
    rows: list[Mapping[str, Any]],
    schema: Sequence[str] | None,
) -> list[str]:
    """Return pinned *schema* order or first-seen key union across *rows*."""
    if schema is not None:
        return list(schema)
    seen: dict[str, None] = {}
    for row in rows:
        for k in row:
            if k not in seen:
                seen[k] = None
    return list(seen)


def _encode_cell(value: Any, sep: str, *, escape: bool = True) -> str:
    """Render a single cell value to its serialised string form.

    ``escape=False`` keeps the raw quoted form for callers that need literal
    backslashes preserved across a write channel.
    """
    if value is None:
        return ""
    if type(value).__module__ == "numpy" and hasattr(value, "item"):
        value = value.item()
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float):
        text = repr(value)
    elif isinstance(value, str):
        text = value
    else:
        text = str(value)

    if escape:
        text = escape_cell(text)
    if any(t in text for t in _QUOTE_TRIGGERS_FIXED) or sep in text:
        escaped = text.replace('"', '""')
        return f'"{escaped}"'
    return text


def _read_quoted(text: str, start: int) -> tuple[str, int]:
    """Read an RFC 4180 quoted field starting just after its opening quote."""
    cell: list[str] = []
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"':
            if i + 1 < n and text[i + 1] == '"':
                cell.append('"')
                i += 2
                continue
            return "".join(cell), i + 1
        cell.append(ch)
        i += 1
    return "".join(cell), i


def _tokenise(text: str, *, sep: str) -> list[list[str]]:
    """Scan *text* into records of cell strings, respecting quoted fields."""
    records: list[list[str]] = []
    fields: list[str] = []
    cell: list[str] = []
    cell_started = False
    i = 0
    n = len(text)
    sep_len = len(sep)

    def flush_record() -> None:
        nonlocal cell_started
        if cell_started or fields:
            fields.append("".join(cell))
            cell.clear()
            cell_started = False
            records.append(list(fields))
            fields.clear()

    while i < n:
        ch = text[i]
        if ch == '"' and not cell:
            quoted, i = _read_quoted(text, i + 1)
            cell.append(quoted)
            cell_started = True
        elif text.startswith(sep, i):
            fields.append("".join(cell))
            cell.clear()
            cell_started = True
            i += sep_len
        elif ch in ("\r", "\n"):
            flush_record()
            i += 2 if ch == "\r" and i + 1 < n and text[i + 1] == "\n" else 1
        else:
            cell.append(ch)
            cell_started = True
            i += 1

    flush_record()
    return records


__all__ = ["dump", "escape_cell", "load", "unescape_cell"]
