"""JSON that arrived as text, read with the slips an assistant makes repaired.

Only for JSON inside a string: a list of calls or a list argument sent as its
text. The arguments of a tool call themselves are parsed by the client and
never pass through here. ``loads`` returns the value and what was repaired,
so the reply can say so; text that is JSON already comes back with no repairs.

Repaired: single quotes, unquoted keys, unquoted words as values, ``=`` for
``:``, a trailing comma, Python's ``True``/``False``/``None``, a line break
inside a string, closing brackets missing at the end. Anything else (a missing
comma, text after the end) is refused: guessing there could change the meaning.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

__all__ = ["loads"]

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_WORD_RE = re.compile(r"[A-Za-z_][\w.\-]*")
_HEX4_RE = re.compile(r"[0-9a-fA-F]{4}")
_ESCAPES = {
    "n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
    "/": "/", "\\": "\\", '"': '"', "'": "'",
}  # fmt: skip
_WORDS = {"true": True, "false": False, "null": None}
_PYTHON_WORDS = {"True": True, "False": False, "None": None}
_NON_JSON_CONSTANTS = frozenset({"NaN", "Infinity"})
_MAX_DEPTH = 128


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON value")


def _finite_float(raw: str) -> float:
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"number out of range {raw!r}")
    return value


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0
        self.depth = 0
        self.repairs: list[str] = []

    def note(self, what: str) -> None:
        if what not in self.repairs:
            self.repairs.append(what)

    def peek(self) -> str:
        while self.at < len(self.text) and self.text[self.at].isspace():
            self.at += 1
        return self.text[self.at] if self.at < len(self.text) else ""

    def fail(self, what: str) -> ValueError:
        return ValueError(f"{what} at character {self.at + 1}")

    def _enter(self) -> None:
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise self.fail("nesting is too deep")

    def _number(self, raw: str) -> int | float:
        try:
            value: int | float = json.loads(raw, parse_float=_finite_float)
        except ValueError:
            raise self.fail(f"invalid number {raw!r}") from None
        self.at += len(raw)
        return value

    def _word(self, word: str) -> Any:
        if word in _NON_JSON_CONSTANTS:
            raise self.fail(f"{word} is not a JSON value")
        self.at += len(word)
        if word in _WORDS:
            return _WORDS[word]
        if word in _PYTHON_WORDS:
            self.note(f"`{word}` for `{json.dumps(_PYTHON_WORDS[word])}`")
            return _PYTHON_WORDS[word]
        self.note(f"unquoted text `{word}`")
        return word

    def value(self) -> Any:
        c = self.peek()
        if c == "{":
            return self.object()
        if c == "[":
            return self.array()
        if c in ('"', "'"):
            return self.string()
        if self.text.startswith("-Infinity", self.at) and not _WORD_RE.match(
            self.text, self.at + len("-Infinity")
        ):
            raise self.fail("-Infinity is not a JSON value")
        found = _NUMBER_RE.match(self.text, self.at)
        if found:
            return self._number(found.group(0))
        found = _WORD_RE.match(self.text, self.at)
        if found:
            return self._word(found.group(0))
        raise self.fail(f"unexpected {c!r}" if c else "the text ends early")

    def _unicode_escape(self) -> str:
        digits = self.text[self.at : self.at + 4]
        if not _HEX4_RE.fullmatch(digits):
            raise self.fail("a \\u escape needs four hex digits")
        code = int(digits, 16)
        self.at += 4
        if 0xD800 <= code <= 0xDBFF and self.text[self.at : self.at + 2] == "\\u":
            low_digits = self.text[self.at + 2 : self.at + 6]
            if _HEX4_RE.fullmatch(low_digits):
                low = int(low_digits, 16)
                if 0xDC00 <= low <= 0xDFFF:
                    self.at += 6
                    return chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00))
        return chr(code)

    def string(self) -> str:
        quote = self.text[self.at]
        if quote == "'":
            self.note("single quotes")
        self.at += 1
        out: list[str] = []
        while True:
            if self.at >= len(self.text):
                raise self.fail("a string is not closed")
            c = self.text[self.at]
            self.at += 1
            if c == quote:
                return "".join(out)
            if c == "\n":
                self.note("a line break inside a string")
            if c != "\\":
                out.append(c)
                continue
            escape = self.text[self.at : self.at + 1]
            self.at += 1
            if escape == "u":
                out.append(self._unicode_escape())
            elif escape in _ESCAPES:
                out.append(_ESCAPES[escape])
            else:
                raise self.fail(f"unknown escape \\{escape}")

    def key(self) -> str:
        if self.peek() in ('"', "'"):
            return self.string()
        found = _WORD_RE.match(self.text, self.at)
        if not found:
            raise self.fail("a key is expected")
        self.at = found.end()
        self.note(f"unquoted key `{found.group(0)}`")
        return found.group(0)

    def closed(self, close: str) -> bool:
        """At the end of an object or a list; one cut off at the end of the
        text counts as closed."""
        c = self.peek()
        if c == close:
            self.at += 1
            return True
        if not c:
            self.note(f"missing closing `{close}`")
            return True
        return False

    def separator(self, close: str) -> None:
        c = self.peek()
        if c == ",":
            self.at += 1
            if self.peek() in (close, ""):
                self.note("a trailing comma")
        elif c and c != close:
            raise self.fail(f"`,` or `{close}` is expected")

    def object(self) -> dict[str, Any]:
        self._enter()
        self.at += 1
        out: dict[str, Any] = {}
        try:
            while not self.closed("}"):
                key = self.key()
                c = self.peek()
                if c == "=":
                    self.note("`=` for `:`")
                elif c != ":":
                    raise self.fail("`:` is expected after a key")
                self.at += 1
                out[key] = self.value()
                self.separator("}")
        finally:
            self.depth -= 1
        return out

    def array(self) -> list[Any]:
        self._enter()
        self.at += 1
        out: list[Any] = []
        try:
            while not self.closed("]"):
                out.append(self.value())
                self.separator("]")
        finally:
            self.depth -= 1
        return out


def _check_depth(root: Any) -> None:
    stack: list[tuple[Any, int]] = [(root, 0)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, dict):
            nxt = depth + 1
            if nxt > _MAX_DEPTH:
                raise ValueError("nesting is too deep at character 1")
            stack.extend((v, nxt) for v in node.values())
        elif isinstance(node, list):
            nxt = depth + 1
            if nxt > _MAX_DEPTH:
                raise ValueError("nesting is too deep at character 1")
            stack.extend((v, nxt) for v in node)


def loads(text: str) -> tuple[Any, tuple[str, ...]]:
    """The value of a JSON text and what had to be repaired to read it.

    Raises ``ValueError`` when it is not JSON even with the repairs.
    """
    try:
        parsed = json.loads(
            text,
            parse_constant=_no_constant,
            parse_float=_finite_float,
        )
    except RecursionError:
        raise ValueError("nesting is too deep at character 1") from None
    except ValueError:
        pass
    else:
        _check_depth(parsed)
        return parsed, ()
    parser = _Parser(text)
    value = parser.value()
    if parser.peek():
        raise parser.fail("text after the end")
    return value, tuple(parser.repairs)
