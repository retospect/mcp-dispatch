"""A call as text: ``<tool> <one JSON object>``.

This is how the library teaches a call and how a guide shows one::

    get {"path": "shelf/add", "title": "Dune"}
    search {"q": "dune", "t": "book"}
    get {"calls": [{"path": "shelf/add"}, {"path": "shelf/find"}]}

``render`` writes it, ``parse`` reads a text that is exactly one call, and
``find`` reads every call in a longer text and says where each one stands.
A host that writes calls into its own hints, or rewrites those in a text, uses
these and does not carry a copy. Standard library only.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterable, Iterator
from functools import lru_cache
from typing import Any, NamedTuple

#: the tools whose calls are looked for in a text unless it is told which
STANDARD_NAMES = ("get", "create", "destroy", "share", "search")

__all__ = ["STANDARD_NAMES", "Found", "find", "parse", "render", "scan"]

_NAME = r"[a-z][a-z0-9_-]*"


class Found(NamedTuple):
    """A call found in a text. ``text[start:end]`` is the call as written, from
    the tool's name through the closing brace of its arguments."""

    tool: str
    arguments: dict[str, Any]
    start: int
    end: int


def render(tool: str, arguments: dict[str, Any]) -> str:
    """The text of a call: the tool, one space, the arguments as one line of
    JSON, in the order given and with non-ASCII characters as they are.

    Put ``path`` first in ``arguments``: a call is read from the left. A key
    whose value is ``None`` is written as ``null``; leave out what is not
    sent. A value that is not JSON raises ``TypeError``.

    A float that JSON does not have (``NaN``, ``Infinity``) is written as
    Python writes it and is not read back: a refusal quotes what a caller
    sent, and must not fail over it.
    """
    return f"{tool} {json.dumps(arguments, ensure_ascii=False)}"


def parse(
    text: str, tools: Iterable[str] | None = STANDARD_NAMES
) -> tuple[str, dict[str, Any]]:
    """The inverse of :func:`render`: ``(tool, arguments)`` of a text that is
    exactly one call, with space around it allowed and nothing else.

    ``tools`` are the names accepted; ``None`` accepts any lower-case name
    (letters, digits, ``_`` and ``-``). Raises ``ValueError`` that names the
    place and what to send when the text is not a call, its arguments are not
    one JSON object, or something follows it.
    """
    names = None if tools is None else tuple(tools)
    start = len(text) - len(text.lstrip())
    found = _start_re(names).match(text, start)
    if found is None:
        accepted = (
            "a tool's name"
            if names is None
            else " or ".join(f"`{n}`" for n in names) or "a tool's name"
        )
        raise ValueError(
            f"`{text.strip()[:60]}` is not a call: start with {accepted}, one"
            " space and one JSON object, e.g. " + '`get {"path": "<package>/<action>"}`'
        )
    arguments, end = _decode(text, found, "call")
    if text[end:].strip():
        rest = text[end:].strip()
        raise ValueError(
            f"`{_shown(text, start)}` goes on after the closing brace of the call,"
            f" at `{rest[:24]}`; send one call and nothing else"
        )
    return found.group(1), arguments


def find(
    text: str,
    tools: Iterable[str] | None = STANDARD_NAMES,
    *,
    skip_broken: bool = False,
) -> Iterator[Found]:
    """Every call in a text, in the order they stand, as :class:`Found`.

    A call starts where one of ``tools`` stands as a word of its own (not
    after a letter, digit, ``_``, ``.``, ``/`` or ``-``) followed by one space
    and ``{``; ``None`` accepts any lower-case name. What follows must be a JSON
    object; a ``{"calls": [...]}`` object is one call here, with the list in
    its arguments. Text inside a call that was found is not searched again.

    A call whose JSON cannot be read raises ``ValueError`` that names the
    place, so that a broken example is not skipped. With ``skip_broken`` it is
    left out, as is a ``NaN`` or ``Infinity``, which are not JSON.
    """
    yield from scan(text, None if tools is None else tuple(tools), "call", skip_broken)


def scan(
    text: str, tools: tuple[str, ...] | None, noun: str, skip_broken: bool
) -> Iterator[Found]:
    """Scan ``text`` for tool calls, naming broken entries with ``noun``."""
    pattern = _start_re(tools)
    pos = 0
    while (found := pattern.search(text, pos)) is not None:
        try:
            arguments, end = _decode(text, found, noun)
        except ValueError:
            if not skip_broken:
                raise
            pos = found.end()
            continue
        yield Found(found.group(1), arguments, found.start(), end)
        pos = end


@lru_cache(maxsize=32)
def _start_re(tools: tuple[str, ...] | None) -> re.Pattern[str]:
    """A tool's name, one space and the brace that opens the arguments. A name
    that stands at the end of a longer one (``forget {``, ``shelf/get {``) is
    not a tool's."""
    if tools is None:
        names = _NAME
    elif tools:
        names = "|".join(map(re.escape, tools))
    else:
        names = "(?!)"  # no tool: nothing is a call
    return re.compile(rf"(?<![\w./-])({names}) (?=\{{)")


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON value; write a number")


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"number out of range {raw!r}")
    return value


_DECODER = json.JSONDecoder(parse_constant=_no_constant, parse_float=_finite_float)


def _decode(text: str, found: re.Match[str], noun: str) -> tuple[dict[str, Any], int]:
    """The arguments that follow a tool's name, and where they end."""
    try:
        arguments, end = _DECODER.raw_decode(text, found.end())
    except json.JSONDecodeError as exc:
        raise ValueError(_not_json(text, found.start(), exc, noun)) from exc
    except RecursionError as exc:
        raise ValueError(
            f"the {noun} `{_shown(text, found.start())}` is not JSON:"
            " nesting is too deep"
        ) from exc
    except ValueError as exc:  # NaN, Infinity
        raise ValueError(
            f"the {noun} `{_shown(text, found.start())}` is not JSON: {exc}"
        ) from exc
    assert isinstance(arguments, dict)  # the text at `found.end()` is `{`
    return arguments, end


def _shown(text: str, start: int) -> str:
    """A call as a message shows it: from the tool's name to the end of its
    line."""
    end = text.find("\n", start)
    shown = text[start : end if end != -1 else None].strip()
    return shown[:200] + "..." if len(shown) > 200 else shown


def _not_json(text: str, start: int, exc: json.JSONDecodeError, noun: str) -> str:
    """What is wrong with a call that cannot be read: the call, the place, and
    for the slips that are made most, what to write."""
    head = f"the {noun} `{_shown(text, start)}` is not JSON: "
    rest = text[exc.pos : exc.pos + 24]
    spot = rest.split("\n")[0].strip()
    if rest[:1] in ("\n", "\r"):  # the decoder stopped at a line break in a string
        return (
            head + "a string goes on past the end of its line. Close it with"
            ' `"`; a line break inside a string is written \\n'
        )
    before, after = text[: exc.pos].rstrip(), text[exc.pos :].lstrip()
    if (after[:1] == "," and after[1:].lstrip()[:1] in ("}", "]")) or (
        after[:1] in ("}", "]") and before.endswith(",")
    ):
        # said in the library's words: the decoder's differ between Pythons
        return head + "a comma stands before a closing bracket; take it out"
    place = f"at `{spot}`" if spot else "where the text ends"
    said = f"{head}{exc.msg.removesuffix(' at')} {place}"
    if noun == "example" and spot.startswith("<"):
        said += (
            ". An example is the call as it is sent. A blank to fill is a"
            ' string, quotes included: "<the id>". A number or true/false has'
            " no blank: write a real value, e.g. 5"
        )
    return said
