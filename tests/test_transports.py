"""One typed edit fixture exercises the direct, terminal and MCP request paths."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel, Field

from mcp_dispatch import (
    CREATE,
    Bound,
    Dispatch,
    DispatchError,
    Host,
    Outcome,
    Plugin,
    action,
    cli,
)
from mcp_dispatch._render import render
from tests.test_mcp import results


class Edit(BaseModel):
    target: str = Field(description="Note name.")
    old: str = Field(min_length=1, description="Unique passage.")
    new: str = Field(description="Replacement text.")
    revision: int | None = Field(default=None, ge=1, description="Expected revision.")


class Notes(Plugin):
    """Edit notes held by the in-memory host."""

    @action(CREATE)
    def edit(self, call: Store, request: Edit) -> str:
        """Replace one passage.

        Returns:
            The proposed replacement.
        """
        call.invoked.append(request.target)
        text, revision = call.notes[request.target]
        if request.revision not in (None, revision) or text.count(request.old) != 1:
            raise DispatchError("Conflict", "Reread this note.")
        return text.replace(request.old, request.new)


INITIAL = {"A": ("red", 1), "B": ("left", 1), "C": ("sun", 1)}


class Store:
    def __init__(self, mode: str):
        self.mode = mode
        self.notes = INITIAL.copy()
        self.authorized: list[tuple[str, frozenset[str]]] = []
        self.invoked: list[str] = []
        self.started: list[str] = []
        self.dispatch = Dispatch()
        self.dispatch.add("notes", Notes)

    def authorize(self, bound: Bound) -> None:
        target = bound.params["target"]
        self.authorized.append((target, bound.supplied))
        if self.mode == "denied" and target == "B":
            raise DispatchError("Denied", "No write access.")

    def run(self, bound: Bound) -> Outcome:
        target = bound.params["target"]
        self.started.append(target)
        if target == "B" and self.mode == "conflict":
            self.notes[target] = "left side", 2
        try:
            payload = bound.run(self)
        except DispatchError as exc:
            return Outcome("refused", error=exc.code, retry="reread")
        if target == "B" and self.mode == "rollback":
            return Outcome("failed", error="RolledBack")
        self.notes[target] = payload, self.notes[target][1] + 1
        if target == "B" and self.mode == "lost":
            return Outcome("unknown", error="Lost", retry="reconcile")
        return Outcome("committed", payload, receipt=f"R{len(self.started)}")

    def request(self) -> Host:
        return Host(lambda tool, path: True, self.authorize, self.run)

    def observations(self) -> tuple[Any, ...]:
        return self.notes, self.authorized, self.started, self.invoked


def edits(mode):
    calls = [
        dict(path="notes/edit", target=target, old=text, new=new, revision=revision)
        for (target, (text, revision)), new in zip(
            INITIAL.items(), ["blue", "right", "moon"], strict=True
        )
    ]
    if mode == "missing":
        del calls[1]["new"]
        calls.pop()
    elif mode == "deletion":
        calls.pop()
        calls[1].update(new="", revision=None)
        del calls[0]["revision"]
    return {"calls": calls}


@pytest.mark.parametrize(
    ("mode", "decisions", "retry", "after"),
    [
        ("missing", "unstarted refused", "fix", ("left", 1)),
        ("denied", "unstarted refused unstarted", "fix", ("left", 1)),
        ("deletion", "committed committed", "none", ("", 2)),
        ("conflict", "committed refused unstarted", "reread", ("left side", 2)),
        ("rollback", "committed failed unstarted", "none", ("left", 1)),
        ("lost", "committed unknown unstarted", "reconcile", ("right", 2)),
    ],
)
def test_direct_cli_and_mcp_keep_identical_outcomes_permissions_and_effects(
    mode, decisions, retry, after, capsys, monkeypatch
):
    """All adapters preflight every edit and keep earlier receipts after a failure."""
    direct, terminal, remote = (Store(mode) for _ in range(3))
    request = edits(mode)
    expected = direct.dispatch.execute(CREATE, request, host=direct.request())
    assert [item.status for item in expected] == decisions.split()
    assert expected[1].retry == retry
    assert direct.notes["B"] == after
    assert (
        direct.started
        == direct.invoked
        == ([] if expected[0].status == "unstarted" else ["A", "B"])
    )
    if direct.started:
        assert expected[0].receipt == "R1"
    if mode == "deletion":
        assert "revision" not in direct.authorized[0][1]
        assert "revision" in direct.authorized[1][1]

    monkeypatch.setitem(
        sys.modules,
        "_transport",
        SimpleNamespace(dispatch=terminal.dispatch, request=terminal.request),
    )
    monkeypatch.setattr(
        cli,
        "settings",
        lambda: {"host": "_transport:dispatch", "request_host": "_transport:request"},
    )
    code = cli.main(["call", CREATE, json.dumps(request)])
    captured = capsys.readouterr()
    assert not captured.err
    (reply,) = results(
        remote.dispatch.server("notes", host=lambda ctx: remote.request()),
        (CREATE, request),
    )
    assert reply.structuredContent == {"items": [asdict(item) for item in expected]}
    assert reply.content[0].text == captured.out.rstrip("\n") == render(expected).text
    assert code == int(reply.isError) == int(mode != "deletion")
    assert terminal.observations() == remote.observations() == direct.observations()
