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
* A cell is wrapped in ``"..."`` when it contains the separator (after
  escaping, only possible for a non-tab ``sep``) or starts with ``"`` so
  :func:`load` never mistakes a leading quote for an RFC 4180 delimiter.
* Bare double quotes inside a cell (not at index 0) pass through verbatim to
  avoid unnecessary token overhead.
* Multi-column all-empty rows emit as bare separators; a single-column empty
  row emits as ``""`` so it stays distinct from trailing blank lines.

``None`` renders as the empty string, booleans as ``true``/``false``, and
floats via ``repr``. Standard library only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

# Characters that require quoting when ``escape=False`` is used; ``sep`` and a
# leading ``"`` are checked separately at runtime.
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


def _check_sep(sep: str) -> None:
    if not sep or any(ch in sep for ch in ("\r", "\n", '"')):
        raise ValueError(
            "toon: sep must be non-empty and must not contain line breaks or quotes"
        )


def escape_cell(text: str) -> str:
    """Replace every row- or column-breaking character in *text* with its
    visible escape."""
    return text.translate(_CELL_ESCAPE_TABLE)


def unescape_cell(text: str) -> str:
    """Reverse :func:`escape_cell`. A stored literal backslash escape comes
    back as the corresponding control character."""
    return _CELL_UNESCAPE_RE.sub(lambda m: _CELL_UNESCAPES[m.group()], text)


def _validate_rows(
    data: Sequence[Mapping[str, Any]] | Mapping[str, Any],
) -> list[Mapping[str, Any]]:
    if isinstance(data, Mapping):
        return [data]
    if isinstance(data, Sequence) and not isinstance(data, str | bytes | bytearray):
        rows = list(data)
        for i, row in enumerate(rows):
            if not isinstance(row, Mapping):
                raise TypeError(
                    f"toon.dump: rows must be mappings; "
                    f"got {type(row).__name__} at index {i}"
                )
        return rows
    raise TypeError(
        f"toon.dump: expected sequence of mappings or a single mapping; "
        f"got {type(data).__name__}"
    )


def _encode_row(row: Mapping[str, Any], columns: Sequence[str], sep: str) -> str:
    encoded = sep.join(encode_cell(row.get(c), sep) for c in columns)
    if len(columns) == 1 and not encoded:
        return '""'
    return encoded


def dump(
    data: Sequence[Mapping[str, Any]] | Mapping[str, Any],
    *,
    sep: str = "\t",
    schema: Sequence[str] | None = None,
) -> str:
    """Serialise *data* as a TOON document with no trailing newline.

    *data* is either a sequence of row mappings or a single mapping (treated as
    a 1-row table). *sep* sets the column delimiter (default tab). When
    *schema* is supplied, columns emit in that order, unlisted keys are dropped,
    and missing keys render as empty cells; otherwise keys union across rows in
    first-seen order.
    """
    _check_sep(sep)
    rows = _validate_rows(data)
    columns = _resolve_columns(rows, schema)
    if not columns:
        return ""
    if not rows:
        return _braced_header(columns, sep)

    header_line = _braced_header(columns, sep)
    body_lines = [_encode_row(row, columns, sep) for row in rows]
    return "\n".join([header_line, *body_lines])


def _braced_header(columns: Sequence[str], sep: str) -> str:
    inner = sep.join(encode_cell(c, sep) for c in columns)
    if len(columns) == 1 and not inner:
        inner = '""'
    return _HEADER_OPEN + inner + _HEADER_CLOSE


def _first_line_end(text: str) -> tuple[int, int]:
    for i, ch in enumerate(text):
        if ch == "\n":
            return i, i + 1
        if ch == "\r":
            return i, i + 2 if i + 1 < len(text) and text[i + 1] == "\n" else i + 1
    return len(text), len(text)


def _parse_records(text: str, *, sep: str) -> tuple[list[str], list[list[str]]]:
    trimmed = text.lstrip("\r\n")
    end, rest = _first_line_end(trimmed)
    first = trimmed[:end]
    if first.startswith(_HEADER_OPEN) and first.endswith(_HEADER_CLOSE):
        inner = first[len(_HEADER_OPEN) : -len(_HEADER_CLOSE)]
        if not inner:
            return [], []
        header_rows = _tokenise(inner, sep=sep)
        header = header_rows[0] if header_rows else []
        rows = _tokenise(trimmed[rest:], sep=sep) if rest < len(trimmed) else []
        return header, rows
    records = _tokenise(trimmed, sep=sep)
    if not records:
        return [], []
    return records[0], records[1:]


def load(text: str, *, sep: str = "\t") -> list[dict[str, str]]:
    """Parse a TOON document back to a list of string-valued dicts.

    *sep* sets the column delimiter (default tab). Tolerates ``\\r\\n`` line
    endings, trailing blank lines, and either braced ``{...}`` or bare header
    lines. Returns ``[]`` for empty, whitespace-only, or header-only input.
    """
    _check_sep(sep)
    if not text or not text.strip():
        return []

    raw_header, raw_rows = _parse_records(text, sep=sep)
    if not raw_header or not raw_rows:
        return []
    header = [unescape_cell(c) for c in raw_header]
    rows = [[unescape_cell(c) for c in rec] for rec in raw_rows]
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


def _needs_quotes(text: str, sep: str) -> bool:
    if (
        any(t in text for t in _QUOTE_TRIGGERS_FIXED)
        or sep in text
        or text.startswith('"')
    ):
        return True
    if len(sep) > 1:
        return any(
            text.endswith(sep[:k]) or text.startswith(sep[k:])
            for k in range(1, len(sep))
        )
    return False


def encode_cell(value: Any, sep: str = "\t", *, escape: bool = True) -> str:
    """Render a single cell value to its serialised TOON string form.

    ``escape=False`` keeps the raw quoted form for callers that need literal
    backslashes preserved across a write channel.
    """
    _check_sep(sep)
    if value is None:
        return ""
    if type(value).__module__ == "numpy" and hasattr(value, "item"):
        value = value.item()
    if value is True:
        text = "true"
    elif value is False:
        text = "false"
    elif isinstance(value, float):
        text = repr(value)
    elif isinstance(value, str):
        text = value
    else:
        text = str(value)
    if escape:
        text = escape_cell(text)
    if _needs_quotes(text, sep):
        escaped = text.replace('"', '""')
        return f'"{escaped}"'
    return text


_encode_cell = encode_cell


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


__all__ = ["dump", "encode_cell", "escape_cell", "load", "unescape_cell"]
