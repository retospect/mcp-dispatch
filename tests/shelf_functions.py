"""A package whose actions are plain functions of a module: what a host's
handlers look like when they are the actions themselves."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from mcp_dispatch import CREATE, GET, DispatchError, action, searches
from mcp_dispatch.docs import parse  # imported, tagged nowhere: not an action


@dataclass
class Call:
    """What the host of these functions hands to every call."""

    who: str
    books: dict[str, str] = field(default_factory=dict)


@action(CREATE)
def lend(
    call: Call, *, book: str, to: str, how: Literal["home", "desk"] = "home"
) -> str:
    """Record that someone has borrowed a book.

    Args:
        book: The book's id, e.g. "b12".
        to: Who borrows it, e.g. "mira".
        how: Where it goes.

    Returns:
        Who has the book now.

    Example:
        create {"path": "shelf/lend", "book": "b12", "to": "mira"}
    """
    if book == "missing":
        raise DispatchError("NotFound", f"no book has the id {book!r}")
    call.books[book] = to
    return f"{to} has {book} ({how}), recorded by {call.who}"


@action(GET)
def who_has(call: Call, *, book: str) -> str:
    """Say who has a book.

    Args:
        book: The book's id, e.g. "b12".

    Returns:
        The borrower, or that it is on the shelf.

    Example:
        get {"path": "shelf/who_has", "book": "b12"}
    """
    return call.books.get(book, "on the shelf")


@searches(kinds=["book"])
def find(call: Call, *, q: str) -> str:
    """Find books by who has them.

    Args:
        q: A borrower's name, e.g. "mira".

    Returns:
        One line for each book.

    Example:
        search {"q": "mira", "t": "book"}
    """
    return "\n".join(b for b, who in call.books.items() if who == q) or "No book."


def helper(text: str) -> str:
    """Untagged: internal."""
    return parse(text).summary
