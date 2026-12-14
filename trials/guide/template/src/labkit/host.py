"""The server: the tools, the plugins, what an assistant is told first."""

from __future__ import annotations

import os
import shutil
import threading
from contextlib import AbstractContextManager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from uuid import uuid4

from labkit.store import Store
from mcp_dispatch import SKILL_SEARCH, Dispatch

if TYPE_CHECKING:
    from mcp_dispatch import Bound, Host, Outcome


def dispatch() -> Dispatch:
    d = Dispatch()
    d.find_plugins()
    d.add_initial_message(
        "You work for the people of a research lab. Through these tools you look"
        " up and keep what the lab runs on."
    )
    d.add_initial_message(SKILL_SEARCH)
    return d


def request_host(file: Path, lock: AbstractContextManager[object]) -> Host:
    """One local request in this single-user, single-process trial server."""
    from mcp_dispatch import DispatchError, Host, Outcome

    def run(bound: Bound) -> Outcome:
        with lock, TemporaryDirectory(dir=file.parent) as directory:
            draft = Path(directory) / "labkit.json"
            if file.exists():
                shutil.copyfile(file, draft)
            store = Store(draft)
            try:
                payload = bound.invoke(store)
            except DispatchError as exc:
                return Outcome("refused", exc.render(), error=exc.code, retry="fix")
            if not bound.tool.writes:
                return Outcome("read", payload)
            store.save()
            draft.replace(file)
            # Local receipt for this confirmed replacement. No replay support.
            return Outcome("committed", payload, receipt=uuid4().hex)

    return Host(lambda tool, path: True, lambda bound: None, run)


def main() -> None:
    file = Path(os.environ.get("LABKIT_DATA", "labkit.json"))
    lock = threading.Lock()
    dispatch().server("labkit", host=lambda ctx: request_host(file, lock)).run()


if __name__ == "__main__":
    main()
