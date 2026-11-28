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
import re
from typing import Any

_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")
_WORD_RE = re.compile(r"[A-Za-z_][\w.\-]*")
_ESCAPES = {
    "n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
    "/": "/", "\\": "\\", '"': '"', "'": "'",
}  # fmt: skip
_WORDS = {"true": True, "false": False, "null": None}
_PYTHON_WORDS = {"True": True, "False": False, "None": None}


class _Parser:
    def __init__(self, text: str) -> None:
        self.text = text
        self.at = 0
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

    def value(self) -> Any:
        c = self.peek()
        if c == "{":
            return self.object()
        if c == "[":
            return self.array()
        if c in ('"', "'"):
            return self.string()
        found = _NUMBER_RE.match(self.text, self.at)
        if found:
            self.at = found.end()
            return json.loads(found.group(0))
        found = _WORD_RE.match(self.text, self.at)
        if not found:
            raise self.fail(f"unexpected {c!r}" if c else "the text ends early")
        self.at = found.end()
        word = found.group(0)
        if word in _WORDS:
            return _WORDS[word]
        if word in _PYTHON_WORDS:
            self.note(f"`{word}` for `{json.dumps(_PYTHON_WORDS[word])}`")
            return _PYTHON_WORDS[word]
        self.note(f"unquoted text `{word}`")
        return word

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
                digits = self.text[self.at : self.at + 4]
                if not re.fullmatch(r"[0-9a-fA-F]{4}", digits):
                    raise self.fail("a \\u escape needs four hex digits")
                out.append(chr(int(digits, 16)))
                self.at += 4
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
            if self.peek() == close:
                self.note("a trailing comma")
        elif c and c != close:
            raise self.fail(f"`,` or `{close}` is expected")

    def object(self) -> dict[str, Any]:
        self.at += 1
        out: dict[str, Any] = {}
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
        return out

    def array(self) -> list[Any]:
        self.at += 1
        out: list[Any] = []
        while not self.closed("]"):
            out.append(self.value())
            self.separator("]")
        return out


def loads(text: str) -> tuple[Any, tuple[str, ...]]:
    """The value of a JSON text and what had to be repaired to read it.

    Raises ``ValueError`` when it is not JSON even with the repairs.
    """
    try:
        return json.loads(text), ()
    except ValueError:
        pass
    parser = _Parser(text)
    value = parser.value()
    if parser.peek():
        raise parser.fail("text after the end")
    return value, tuple(parser.repairs)
