"""The server: the tools, the plugins, what an assistant is told first."""

from __future__ import annotations

import os
from pathlib import Path

from mcp_dispatch import SKILL_SEARCH, Dispatch

from labkit.store import Store


def dispatch() -> Dispatch:
    d = Dispatch()
    d.find_plugins()
    d.add_initial_message(
        "You work for the people of a research lab. Through these tools you look"
        " up and keep what the lab runs on."
    )
    d.add_initial_message(SKILL_SEARCH)
    return d


def main() -> None:
    store = Store(Path(os.environ.get("LABKIT_DATA", "labkit.json")))
    # every action gets the store as its first argument, `call`
    dispatch().server("labkit", call=lambda ctx: store).run()


if __name__ == "__main__":
    main()
