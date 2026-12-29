"""Plain text tables for a terminal."""

import re
import unicodedata
from collections.abc import Iterator, Sequence
from itertools import accumulate, zip_longest

__all__ = ["render", "wrap_line"]

_SEPARATOR = " | "


def _width(text: str) -> int:
    if text.isascii():
        return len(text)
    return sum(
        2 if unicodedata.east_asian_width(char) in ("F", "W") else 1
        for char in text
        if unicodedata.category(char) not in ("Mn", "Me", "Cf")
    )


def wrap_line(line: str, width: int) -> list[str]:
    """Wrap at whitespace, keeping words intact."""
    lines: list[str] = []
    current = ""
    used = 0
    for token in re.findall(r"\s*\S+", line.expandtabs()):
        size = _width(token)
        if current and used + size > width:
            lines.append(current)
            current = ""
        if not current:
            token = token.lstrip()
            size = _width(token)
            used = 0
        current += token
        used += size
    return [*lines, current]


def render(
    headings: tuple[str, ...], rows: Sequence[tuple[str, ...]], width: int
) -> Iterator[str]:
    """Yield a header, rule and rows, with wrapped cells aligned beneath them."""
    columns = list(zip(headings, *rows, strict=True))
    natural = [max(1, max(map(_width, column))) for column in columns]
    words = [
        max((_width(word) for cell in column for word in cell.split()), default=1)
        for column in columns
    ]
    spacing = len(_SEPARATOR)
    room = max(len(headings), width - spacing * (len(headings) - 1))

    # Leave room for prose in the last column, then borrow it back if the
    # other columns need it for words that cannot be split.
    sizes = natural.copy()
    sizes[-1] = min(natural[-1], max(words[-1], room // 2))
    for floors in (words, list(map(_width, headings)), [1] * len(headings)):
        excess = sum(sizes) - room
        if excess <= 0:
            break
        for i in sorted(range(len(sizes)), key=lambda i: floors[i] - sizes[i]):
            reduction = min(max(0, sizes[i] - max(1, floors[i])), excess)
            sizes[i] -= reduction
            excess -= reduction
    sizes[-1] = min(natural[-1], room - sum(sizes[:-1]))
    starts = list(accumulate((size + spacing for size in sizes), initial=0))

    def row_lines(row: tuple[str, ...]) -> Iterator[str]:
        cells = [wrap_line(cell, size) for cell, size in zip(row, sizes)]
        for index, parts in enumerate(zip_longest(*cells, fillvalue="")):
            widths = list(map(_width, parts))
            if starts[-1] - spacing > width or any(
                used > size for used, size in zip(widths, sizes)
            ):
                # A word that cannot fit its column takes a line of its own.
                for part, start, used in zip(parts, starts, widths):
                    if part:
                        yield " " * min(start, max(0, width - used)) + part
            else:
                separator = _SEPARATOR if index == 0 else " " * spacing
                yield separator.join(
                    part + " " * (size - used)
                    for part, size, used in zip(parts, sizes, widths)
                ).rstrip()

    yield from row_lines(headings)
    yield "-+-".join("-" * size for size in sizes)[:width]
    for row in rows:
        yield from row_lines(row)
