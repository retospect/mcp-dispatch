"""Installed capabilities use a real registry and a fresh in-memory host per case."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Self

import pytest
from pydantic import BaseModel, Field, model_validator

from mcp_dispatch import (
    CREATE,
    GET,
    Bound,
    Dispatch,
    DispatchError,
    Host,
    Outcome,
    PackageFileHit,
    PackageFiles,
    Plugin,
    action,
    package_file_plugin,
)
from mcp_dispatch._scenarios import observe
from mcp_dispatch.check import check_scenarios, problems, run_problems


class Edit(BaseModel):
    target: str = Field(description="Note ID", examples=["A"])
    old: str = Field(min_length=1, description="Unique passage", examples=["red"])
    new: str = Field(description="Replacement, empty to delete", examples=["blue"])
    expect: int | None = Field(default=None, ge=1, description="Revision", examples=[1])


class Memory(Plugin):
    """Read and conditionally edit notes."""

    @action(GET)
    def read(self, call, *, target: str) -> str:
        """Read a note and its revision.

        Args:
            target: Note ID, e.g. "B".
        Returns: Text and revision as a JSON pair.
        Example: get {"path":"memory/read","target":"B"}
        """
        return json.dumps(call.notes[target])

    @action(CREATE)
    def edit(self, call, request: Edit) -> str:
        """Replace one unique passage at an expected revision.

        Returns: Updated note text.
        Example: create {"path":"memory/edit","target":"A","old":"red","new":"blue","expect":1}
        """
        call.started.append(request.target)
        text, version = call.notes[request.target]
        if request.expect not in (version, None) or text.count(request.old) != 1:
            raise DispatchError("Conflict", "Reread this note before editing.")
        changed = text.replace(request.old, request.new)
        call.notes[request.target] = changed, version + 1
        return changed


class Todo(Plugin):
    """Keep track of unfinished tasks."""

    @action(CREATE)
    def complete(self, call, *, key: str) -> str:
        """Mark an open task as done.

        Args:
            key: Task ID, e.g. "T1".
        Returns: Completed task ID.
        Example: create {"path":"todo/complete","key":"T1"}
        """
        if key not in call.open_tasks:
            raise DispatchError("NotFound", "Choose an open task.")
        call.open_tasks.remove(key)
        return key


class Board(BaseModel, extra="forbid"):
    version: Literal[1]
    placement: dict[str, tuple[int, int]]
    routing: list[str]

    @classmethod
    def decode(cls, raw: bytes) -> Board:
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("version") == 0 and "place" in data:
            data = {
                "version": 1,
                "placement": data["place"],
                "routing": data.get("routing", []),
            }
        return cls.model_validate(data)


class Atom(BaseModel, extra="forbid"):
    element: str
    xyz: tuple[float, float, float]


class Assembly(BaseModel, extra="forbid"):
    version: Literal[1]
    units: Literal["nm", "Å"]
    atoms: dict[str, Atom]
    bonds: list[tuple[str, str]]

    @model_validator(mode="after")
    def check_endpoints(self) -> Self:
        if any(end not in self.atoms for bond in self.bonds for end in bond):
            raise ValueError("A bond has a missing endpoint.")
        return self

    @classmethod
    def decode(cls, raw: bytes) -> Assembly:
        return cls.model_validate_json(raw)


board = Board(version=1, placement={"C1": (0, 1), "R1": (10, 20)}, routing=["C1 to R1"])
assembly = Assembly(
    version=1,
    units="Å",
    atoms={
        "a": Atom(element="C", xyz=(0, 0, 0)),
        "b": Atom(element="O", xyz=(1, 1, 1)),
    },
    bonds=[("a", "b")],
)
codecs: dict[str, type[Board] | type[Assembly]] = {"board": Board, "assembly": Assembly}


@dataclass
class Store:
    contents: dict[str, tuple[bytes, str]] = field(default_factory=dict)
    history: dict[str, list[bytes]] | None = None
    sequence: int = 0

    def read(self, name):
        return self.contents[name]

    def write_bytes(self, name, data, *, expect):
        current = self.contents.get(name)
        if expect != (current[1] if current else None):
            raise DispatchError("Conflict", "Reopen the document.")
        if current and self.history is not None:
            self.history.setdefault(name, []).append(current[0])
        self.sequence += 1
        revision = f"v{self.sequence}"
        self.contents[name] = data, revision
        return revision

    def undo(self, name):
        if not self.history or not self.history.get(name):
            raise DispatchError("NoHistory", "No earlier version.")
        self.sequence += 1
        revision = f"v{self.sequence}"
        self.contents[name] = self.history[name].pop(), revision
        return revision


class Documents(Plugin):
    """Reopen and save whole designs."""

    @action(GET)
    def read(self, call, *, name: str) -> str:
        """Read a design with its store revision.

        Args:
            name: Design name, e.g. "board".
        Returns: Decoded design and store revision as a JSON pair.
        Example: get {"path":"document/read","name":"board"}
        """
        raw, revision = call.store.read(name)
        design = codecs[name].decode(raw)
        return json.dumps([design.model_dump(), revision])

    @action(CREATE)
    def save(
        self, call, *, name: str, data: dict[str, Any], expect: str | None = None
    ) -> str:
        """Validate a design and replace the version just read.

        Args:
            name: Design name, e.g. "board".
            data: Design, e.g. {"version":1,"placement":{"C1":[2,1]},"routing":[]}.
            expect: Revision read, e.g. "v1". Omit to create.
        Returns: New store revision.
        Example: create {"path":"document/save","name":"board","data":{"version":1,"placement":{"C1":[2,1]},"routing":[]},"expect":"v1"}
        """
        try:
            design = codecs[name].decode(json.dumps(data).encode())
        except ValueError as exc:
            raise DispatchError("Invalid", "Check the design and version.") from exc
        return call.store.write_bytes(
            name, design.model_dump_json().encode(), expect=expect
        )

    @action(CREATE)
    def undo(self, call, *, name: str) -> str:
        """Restore the last saved design when history is available.

        Args:
            name: Design name, e.g. "board".
        Returns: Revision of the restored design.
        Example: create {"path":"document/undo","name":"board"}
        """
        return call.store.undo(name)


@dataclass
class State:
    notes: dict[str, tuple[str, int]] = field(
        default_factory=lambda: {"A": ("red", 1), "B": ("left", 1), "C": ("up", 1)}
    )
    started: list[str] = field(default_factory=list)
    race: bool = False
    open_tasks: set[str] = field(default_factory=lambda: {"T1", "T2"})
    store: Store = field(default_factory=Store)
    commits: int = 0

    def __post_init__(self):
        for name, design in (("board", board), ("assembly", assembly)):
            self.store.write_bytes(name, design.model_dump_json().encode(), expect=None)

    def run(self, bound: Bound) -> Outcome:
        if self.race and self.started == ["A"]:
            self.notes["B"] = ("turn left", 2)
            self.race = False
        try:
            result = bound.invoke(self)
        except DispatchError as exc:
            retry = "reread" if exc.code == "Conflict" else "fix"
            return Outcome("refused", error=exc.code, retry=retry)
        if not bound.tool.writes:
            return Outcome("read", result)
        self.commits += 1
        return Outcome("committed", result, receipt=f"R{self.commits}")


class Almanac(Plugin):
    """Calendar defaults."""

    package_files = PackageFiles(
        Path(__file__).parent / "data/package_files", ("reference/",)
    )


def references(call, *, q, names, limit):
    rows = []
    for name in sorted(names):
        text = dispatch.registry.files.read_text(name)
        if q.lower() in text.lower():
            rows.append(
                PackageFileHit(name, hashlib.sha256(text.encode()).hexdigest(), text)
            )
    return rows[:limit]


dispatch = Dispatch(skill_search="words", builtin_skills=False)
dispatch.add("memory", Memory)
dispatch.add("todo", Todo)
dispatch.add("document", Documents)
dispatch.add("almanac", Almanac)
dispatch.add("package-file", package_file_plugin(GET, find=references))


@contextmanager
def make() -> Iterator[tuple[Host, State]]:
    state = State()

    def visible(tool, path):
        return path != "document/undo" or state.store.history is not None

    try:
        yield Host(visible, lambda _: None, state.run), state
    finally:
        state.notes.clear()
        state.open_tasks.clear()
        state.store.contents.clear()
        state.store.history = None


def edits():
    return [
        {
            "path": "memory/edit",
            "target": "A",
            "old": "red",
            "new": "blue",
            "expect": 1,
        },
        {
            "path": "memory/edit",
            "target": "B",
            "old": "left",
            "new": "right",
            "expect": 1,
        },
    ]


def edit_and_delete(send, state):
    calls = edits()
    calls[1]["new"] = ""
    a, b = send(CREATE, {"calls": calls})
    assert (a.status, b.status) == ("committed", "committed")
    assert (a.receipt, b.receipt) == ("R1", "R2")
    assert (a.payload, b.payload) == ("blue", "")
    assert state.notes == {"A": ("blue", 2), "B": ("", 2), "C": ("up", 1)}


def missing_replacement(send, state):
    calls = edits()
    del calls[1]["new"]
    before = state.notes.copy()
    a, b = send(CREATE, {"calls": calls})
    assert (a.status, b.status, b.error) == ("unstarted", "refused", "BadInput")
    assert state.notes == before and not state.started


def reconcile(send, state):
    state.race = True
    calls = [
        *edits(),
        {"path": "memory/edit", "target": "C", "old": "up", "new": "down", "expect": 1},
    ]
    a, b, c = send(CREATE, {"calls": calls})
    assert (a.status, a.receipt) == ("committed", "R1")
    assert (b.status, b.error, b.retry) == ("refused", "Conflict", "reread")
    assert c.status == "unstarted"
    assert state.started == ["A", "B"]
    assert state.notes == {"A": ("blue", 2), "B": ("turn left", 2), "C": ("up", 1)}
    (read,) = send(GET, {"path": "memory/read", "target": "B"})
    assert read.status == "read"
    text, revision = json.loads(read.payload)
    assert text == "turn left"
    (retry,) = send(CREATE, {**calls[1], "expect": revision})
    assert (retry.status, retry.receipt) == ("committed", "R2")
    assert state.notes == {"A": ("blue", 2), "B": ("turn right", 3), "C": ("up", 1)}
    assert state.started == ["A", "B", "B"]


def complete(send, state):
    call = {"path": "todo/complete", "key": "T1"}
    (first,) = send(CREATE, call)
    assert (first.status, first.payload) == ("committed", "T1")
    assert state.open_tasks == {"T2"}
    (again,) = send(CREATE, call)
    assert (again.status, again.error) == ("refused", "NotFound")
    assert state.open_tasks == {"T2"} and state.commits == 1


def reopen(send, name):
    (read,) = send(GET, {"path": "document/read", "name": name})
    assert read.status == "read"
    return json.loads(read.payload)


def move(send, state, name, initial, changed):
    original, revision = reopen(send, name)
    assert original == initial.model_dump(mode="json")
    call = {"path": "document/save", "name": name, "expect": revision}
    (saved,) = send(CREATE, {**call, "data": changed.model_dump(mode="json")})
    assert saved.status == "committed" and saved.payload != revision
    raw, current = state.store.read(name)
    assert type(initial).decode(raw) == changed
    assert reopen(send, name) == [changed.model_dump(mode="json"), current]
    assert current == saved.payload
    (stale,) = send(CREATE, {**call, "data": original})
    assert (stale.status, stale.error, stale.retry) == ("refused", "Conflict", "reread")
    assert state.store.read(name) == (raw, current)


def move_component(send, state):
    moved = board.model_copy(deep=True)
    moved.placement["C1"] = (3, 4)
    move(send, state, "board", board, moved)
    (help_page,) = send(GET, {"path": "document/?"})
    assert help_page.status == "read"
    assert ("undo" in help_page.payload) == (state.store.history is not None)


def restore_board(send, state):
    state.store.history = {}
    move_component(send, state)
    (restored,) = send(CREATE, {"path": "document/undo", "name": "board"})
    assert restored.status == "committed" and restored.payload != "v1"
    assert reopen(send, "board") == [board.model_dump(mode="json"), restored.payload]
    assert state.store.read("board") == (
        board.model_dump_json().encode(),
        restored.payload,
    )


def move_atom(send, state):
    moved = assembly.model_copy(deep=True)
    moved.atoms["a"].xyz = (2.5, 0, 0)
    move(send, state, "assembly", assembly, moved)


def dangling_bond(send, state):
    raw, revision = state.store.read("assembly")
    data = assembly.model_dump(mode="json")
    data["bonds"] = [["a", "missing"]]
    (result,) = send(
        CREATE,
        {"path": "document/save", "name": "assembly", "data": data, "expect": revision},
    )
    assert (result.status, result.error) == ("refused", "Invalid")
    assert state.store.read("assembly") == (raw, revision)
    assert state.commits == 0


def originals(send, state):
    request = {"path": "package-file/get"}
    (listing,) = send(GET, request | {"id": "almanac"})
    assert listing.status == "read"
    assert listing.payload.splitlines() == [
        "almanac/reference/old.md [indexed]",
        "almanac/reference/seasons.md [indexed]",
        "almanac/templates/calendar.json [directory]",
    ]
    (original,) = send(GET, request | {"id": "almanac/templates/calendar.json"})
    assert (
        original.status == "read"
        and original.payload == '{"label":"solstice template"}\n'
    )
    (matches,) = send("search", {"q": "solstice"})
    assert matches.status == "read"
    assert (
        "Meridian marker A" in matches.payload and "Lantern marker" in matches.payload
    )
    assert "template" not in matches.payload and state.commits == 0


scenarios = (
    {
        ("package-file", "originals"): originals,
        ("memory", "edit"): edit_and_delete,
        ("memory", "preflight"): missing_replacement,
        ("memory", "conflict"): reconcile,
        ("todo", "complete"): complete,
        ("board", "move"): move_component,
        ("board", "undo"): restore_board,
        ("assembly", "move"): move_atom,
        ("assembly", "dangling-bond"): dangling_bond,
    },
    make,
)


def test_installed_scenarios():
    """Each advertised workflow proves its effect or refusal on the installed host."""
    assert problems(dispatch) == []
    assert run_problems(dispatch, State) == []
    rows = check_scenarios(dispatch, *scenarios)
    assert len(rows) == len(scenarios[0])
    assert [row for row in rows if row["outcome"] != "passed"] == []


def test_the_family_upgrades_the_design_separately_from_the_store_revision():
    """Legacy placement fields are decoded and malformed or future data is rejected."""
    legacy = b'{"version":0,"place":{"C1":[0,1],"R1":[10,20]},"routing":["C1 to R1"]}'
    assert Board.decode(legacy) == board
    for codec in (Board, Assembly):
        for raw in (b"{", b'{"version":2}'):
            with pytest.raises(ValueError):
                codec.decode(raw)


def test_an_absent_revision_creates_only_once():
    """A second create leaves the first writer's bytes and revision untouched."""
    store = Store()
    revision = store.write_bytes("paper", b"one", expect=None)
    with pytest.raises(DispatchError, match="Reopen"):
        store.write_bytes("paper", b"two", expect=None)
    assert store.read("paper") == (b"one", revision)


def test_one_observed_case_records_order_and_receipt_digests_without_payloads():
    """The runner can attach evidence to this test without repeating the workflow."""
    events = []
    observed: list[dict[str, Any]] = []
    outer: list[dict[str, Any]] = []

    @contextmanager
    def track():
        with make() as (host, fixture):
            events.append("setup")
            yield host, fixture
            events.append("teardown")

    def workflow(send, fixture):
        events.append("workflow")
        first, second = send(CREATE, {"calls": edits()})
        assert first.status == second.status == "committed"
        assert fixture.notes["B"] == ("right", 2)
        (refused,) = send(CREATE, edits()[0])
        assert refused.status == "refused" and fixture.notes["A"] == ("blue", 2)

    with observe(outer.append):
        with observe(observed.append):
            (row,) = check_scenarios(dispatch, {("probe", "résult"): workflow}, track)
        check_scenarios(dispatch, {("probe", "nested"): lambda *_: None}, make)
    check_scenarios(dispatch, {("probe", "outside"): lambda *_: None}, make)
    assert [r["case"] for r in outer] == ["nested"]
    assert events == ["setup", "workflow", "teardown"]
    assert (
        row["selected"] is True and row["outcome"] == "passed" and row["reason"] == ""
    )
    assert isinstance(row["duration"], float) and row["duration"] >= 0
    assert len(observed) == 1
    trace = observed[0].pop("trace")
    assert observed == [row]
    commits = [
        {
            "status": "committed",
            "error": None,
            "retry": "none",
            "receipt_digest": "sha256:" + hashlib.sha256(receipt).hexdigest(),
        }
        for receipt in (b"R1", b"R2")
    ]
    conflict = {
        "status": "refused",
        "error": "Conflict",
        "retry": "reread",
        "receipt_digest": None,
    }
    assert trace == [
        {"tool": "create", "outcomes": commits},
        {"tool": "create", "outcomes": [conflict]},
    ]
    evidence = json.dumps(
        {"capability": "probe", "case": "résult", "trace": trace},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    assert row["evidence"] == "sha256:" + hashlib.sha256(evidence.encode()).hexdigest()


def test_a_failure_is_located_without_leaking_inputs_or_interrupting_other_cases():
    """Each case gets a fresh scope and is disposed even if an assertion fails."""
    fixtures: list[State] = []
    observed: list[dict[str, Any]] = []

    @contextmanager
    def track():
        with make() as (host, fixture):
            fixtures.append(fixture)
            yield host, fixture

    def wrong(send, fixture):
        (row,) = send(CREATE, {**edits()[0], "new": "SECRET"})
        assert row.payload != "SECRET"

    def right(send, fixture):
        (row,) = send(CREATE, edits()[0])
        assert row.status == "committed" and fixture.notes["A"] == ("blue", 2)

    with observe(observed.append):
        a, b, c = check_scenarios(
            dispatch,
            {
                ("probe", "no-call"): lambda *_: None,
                ("probe", "wrong"): wrong,
                ("probe", "right"): right,
            },
            track,
        )
    assert [r["case"] for r in observed] == ["no-call", "wrong", "right"]
    assert [r["outcome"] for r in (a, b, c)] == ["failed", "failed", "passed"]
    assert "send" in str(a["reason"]) and observed[0]["trace"] == []
    assert "AssertionError at test_scenarios.py:" in str(b["reason"])
    assert "SECRET" not in json.dumps(observed)
    assert len(fixtures) == 3 and len({id(f) for f in fixtures}) == 3
    assert all(not f.notes for f in fixtures)


@pytest.mark.parametrize("stage", ["setup", "host", "workflow", "teardown"])
def test_failed_fixtures_and_broken_workflows_leave_incomplete_evidence(stage):
    """Neither an exception nor a malformed host can count as a successful case."""

    @contextmanager
    def broken():
        if stage == "setup":
            raise ValueError("SECRET")
        with make() as (host, fixture):
            yield (None if stage == "host" else host), fixture
        if stage == "teardown":
            raise AssertionError("SECRET")

    def workflow(send, fixture):
        (read,) = send(GET, {"path": "memory/read", "target": "A"})
        assert read.status == "read" and json.loads(read.payload) == list(
            fixture.notes["A"]
        )
        if stage == "workflow":
            raise RuntimeError("SECRET")

    (row,) = check_scenarios(dispatch, {("probe", stage): workflow}, broken)
    assert row["outcome"] == "incomplete" and "SECRET" not in str(row)
    assert ("setup" if stage == "host" else stage) in str(row["reason"]).lower()


def test_a_fixture_cannot_suppress_a_failed_assertion():
    """A swallowed exception still records the failure from inside the workflow."""

    @contextmanager
    def swallowed():
        with suppress(AssertionError), make() as pair:
            yield pair

    def wrong(send, fixture):
        (result,) = send(CREATE, edits()[0])
        assert result.status == "refused"

    (row,) = check_scenarios(dispatch, {("probe", "suppression"): wrong}, swallowed)
    assert row["outcome"] == "failed"


@pytest.mark.parametrize("key", ["bad", ("a",), ("a", ""), (" a", "b"), ("a", 1)])
def test_bad_ids_are_rejected_before_the_first_case_starts(key):
    """A malformed provider cannot leave a partial run of earlier cases."""
    called = []
    cases = {("probe", "valid"): lambda *_: called.append(1), key: lambda *_: None}
    with pytest.raises(ValueError, match="nonempty"):
        check_scenarios(dispatch, cases, make)
    assert not called


def test_registration_requires_nonempty_cases_and_one_implementation_per_key():
    """Missing, duplicate and uncallable registrations fail before any setup."""

    class Duplicate(dict):
        def items(self):
            return list(super().items()) * 2

    with pytest.raises(ValueError, match="at least one"):
        check_scenarios(dispatch, {}, make)
    for cases in (
        Duplicate({("probe", "dup"): complete}),
        {("probe", "missing"): None},
    ):
        with pytest.raises(ValueError, match="one callable"):
            check_scenarios(dispatch, cases, make)
