"""A call made without a client: from the words of a command line, with the
same tools, paths and arguments as over MCP."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    Bound,
    DispatchError,
    Host,
    Outcome,
    Plugin,
    Registry,
    action,
    cli,
    command,
    searches,
)

FORM = (
    "next: a call is written <tool> [<path>] [<key>=<value> ...], e.g. create"
    " shelf/add title=Dune, or with its JSON as an example shows it: create"
    """ '{"path": "shelf/add", "title": "Dune"}'"""
)


class Shelf(Plugin):
    """Books on a shelf."""

    @action(CREATE)
    def add(
        self,
        call: Any,
        *,
        title: str,
        copies: int = 1,
        used: bool = False,
        tags: list[str] | None = None,
    ) -> str:
        """Put a book on the shelf.

        Args:
            title: The book's title, e.g. "Dune".
            copies: How many, e.g. 2.
            used: Whether it is used.
            tags: Labels, e.g. ["sf"].

        Returns:
            What was added.

        Example:
            create {"path": "shelf/add", "title": "Dune"}
        """
        if title == "Necronomicon":
            raise DispatchError("Forbidden", "that book stays off the shelf")
        if call is not None:
            call.append(title)
        return f"{title!r} x{copies} used={used} tags={tags} call={call!r}"

    @action(GET)
    def show(self, call: Any, *, book: str) -> str:
        """Show a book.

        Args:
            book: The book's id, e.g. "b1".

        Returns:
            The book.

        Example:
            get {"path": "shelf/show", "book": "b1"}
        """
        return f"book {book}"

    @searches(kinds=["book"])
    def find(self, call: Any, *, q: str) -> str:
        """Find books.

        Args:
            q: Words, e.g. "dune".

        Returns:
            The books.

        Example:
            search {"q": "dune", "t": "book"}
        """
        return f"books for {q}"


@pytest.fixture
def registry() -> Registry:
    found = Registry()
    found.register("shelf", Shelf)
    return found


# --- the words of a command line ------------------------------------------------


def test_the_words_are_a_path_and_arguments_each_as_its_text():
    assert command.arguments(["shelf/add", "title=Dune", "copies=2"]) == {
        "path": "shelf/add",
        "title": "Dune",
        "copies": "2",
    }
    # a search has no path; a value may hold `=` and may be empty
    assert command.arguments(["q=a=b", "t="]) == {"q": "a=b", "t": ""}
    assert command.arguments([]) == {}
    assert command.arguments(["?"]) == {"path": "?"}


def test_the_words_may_be_the_json_of_the_call_as_an_example_writes_it():
    assert command.arguments(['{"path": "shelf/add", "copies": 2}']) == {
        "path": "shelf/add",
        "copies": 2,
    }
    assert command.arguments([' {"calls": [{"q": "dune"}]}']) == {
        "calls": [{"q": "dune"}]
    }


@pytest.mark.parametrize(
    ("words", "said"),
    [
        (["shelf/add", "Dune"], "'Dune' is not <key>=<value>"),
        (["shelf/add", "=Dune"], "'=Dune' is not <key>=<value>"),
        (["title=Dune", "title=Emma"], "`title` is given twice"),
        (["shelf/add", "path=shelf/show"], "`path` is given twice"),
    ],
)
def test_words_that_are_no_call_are_refused_with_the_form(words, said):
    with pytest.raises(DispatchError) as caught:
        command.arguments(words)
    assert caught.value.render() == f"[error:BadInput] {said}\n{FORM}"


def test_json_that_cannot_be_read_is_refused_with_the_form():
    with pytest.raises(DispatchError) as caught:
        command.arguments(['{"path": "shelf/add",}'])
    assert caught.value.render().startswith("[error:BadInput] the call is not JSON: ")
    assert caught.value.render().endswith(FORM)


# --- the answer -----------------------------------------------------------------


def test_a_call_is_answered_as_over_mcp_and_its_text_values_are_read_by_the_hints(
    registry,
):
    """Reads retain their text, and a confirmed write supplies its receipt."""
    words = ["shelf/add", "title=Dune", "copies=2", "used=true", 'tags=["sf", "old"]']
    said, well = command.outcome(registry, "create", command.arguments(words))
    assert well
    assert said.splitlines()[0] == "'Dune' x2 used=True tags=['sf', 'old'] call=None"
    assert '[1] committed receipt="local-' in said
    assert command.answer(registry, "search", {"q": "dune", "t": "book"}) == (
        "books for dune"
    )
    # help runs nothing, on any tool
    assert command.answer(registry, "get", {"path": "shelf/add?"}).startswith(
        "shelf/add (tool: create): Put a book on the shelf."
    )


def test_a_refused_call_is_answered_with_its_error_and_did_not_go_well(registry):
    """A refused write reports its payload, status and retry advice."""
    said, well = command.outcome(registry, "get", {"path": "shelf/add", "title": "x"})
    assert not well
    assert said.startswith(
        "[error:BadInput] shelf/add goes through the `create` tool, not `get`"
    )
    # also one the action raises
    said, well = command.outcome(
        registry, "create", {"path": "shelf/add", "title": "Necronomicon"}
    )
    assert not well and said == (
        "[error:Forbidden] that book stays off the shelf\n"
        '[1] refused error="Forbidden" retry=fix'
    )
    assert command.outcome(registry, "create", {"calls": []})[1] is False


def test_the_host_makes_each_checked_call_itself(registry):
    """A text-only callback cannot confirm a write."""
    seen: list[str] = []

    def run(bound: Bound) -> str:
        seen.append(bound.action.path)
        return bound.run(["given"])

    said = command.answer(registry, "create", {"path": "shelf/add", "title": "D"}, run)
    assert "call=['given', 'D']" in said and seen == ["shelf/add"]
    assert said.endswith("[1] unknown retry=reconcile")


def test_a_list_of_calls_is_reported_and_went_well_only_if_every_call_did(registry):
    """The position of a refused item remains visible alongside successful reads."""
    calls = [{"path": "shelf/show", "book": "b1"}, {"path": "shelf/show", "book": "b2"}]
    said, well = command.outcome(registry, "get", {"calls": calls})
    assert (
        well and said == "[1] read retry=none\nbook b1\n\n[2] read retry=none\nbook b2"
    )
    said, well = command.outcome(registry, "get", {"calls": [*calls, {"path": "x/y"}]})
    assert not well and '[3] refused error="NotFound" retry=fix' in said


def test_an_unknown_tool_never_lists_other_tools(registry):
    """A private or absent tool yields the same parsed refusal."""
    said, ok = command.outcome(registry, "read", {"path": "shelf/show"})
    assert not ok and "this host has no tool 'read'" in said
    assert "create" not in said


# --- the command ----------------------------------------------------------------

HOST = """\
from mcp_dispatch import Dispatch

from tests.test_command import Shelf

LOG = []


def dispatch() -> Dispatch:
    made = Dispatch()
    made.add("shelf", Shelf)
    return made


def log() -> list:
    return LOG


class Open:
    def __enter__(self):
        LOG.append("opened")
        return LOG

    def __exit__(self, kind, *rest):
        LOG.append("closed" if kind is None else f"left on {kind.__name__}")


def transaction() -> Open:
    return Open()


def broken():
    raise RuntimeError("the store is closed")
"""


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A project whose pyproject names its host; the module, to look into."""
    (tmp_path / "shelfhost.py").write_text(HOST, encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n', encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, "shelfhost", raising=False)
    return importlib.import_module("shelfhost")


def run(capsys: pytest.CaptureFixture[str], *words: str) -> tuple[int, str, str]:
    code = cli.main(["call", *words])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_the_command_makes_a_call_and_prints_its_answer(host, capsys):
    """Each local write supplies a separate transient receipt."""
    receipts = []
    for copies, words in [
        (2, ["shelf/add", "title=Dune", "copies=2"]),
        (1, ['{"path": "shelf/add", "title": "Dune"}']),
    ]:
        code, out, err = run(capsys, "create", *words)
        assert code == 0 and not err
        payload, receipt = out.splitlines()
        assert payload == f"'Dune' x{copies} used=False tags=None call=None"
        assert receipt.startswith('[1] committed receipt="local-')
        receipts.append(receipt)
    assert receipts[0] != receipts[1]
    assert run(capsys, "search", "q=dune", "t=book") == (0, "books for dune\n", "")
    code, out, _ = run(capsys, "get", "shelf/?")
    assert code == 0 and out.startswith("shelf: Books on a shelf.")


def test_a_refused_call_prints_its_error_and_returns_1(host, capsys):
    code, out, err = run(capsys, "create", "shelf/add", "copies=two")
    assert (code, err) == (1, "")
    assert out.startswith("[error:BadInput] shelf/add: `title` is missing; `copies`: ")


def test_only_unparsed_words_return_2(host, capsys):
    """The executor rejects a parsed request for an unknown tool with exit one."""
    code, out, err = run(capsys, "create", "shelf/add", "Dune")
    assert (code, out) == (2, "")
    assert err == f"[error:BadInput] 'Dune' is not <key>=<value>\n{FORM}\n"
    code, out, err = run(capsys, "read", "shelf/show", "book=b1")
    assert code == 1 and not err and "this host has no tool 'read'" in out


def test_the_actions_get_what_the_function_the_project_names_returns(host, capsys):
    """The local adapter exits each item context before confirming it."""
    code, out, _ = run(
        capsys, "--call", "shelfhost:log", "create", "shelf/add", "title=D"
    )
    assert code == 0 and "call=['D']\n" in out
    assert host.LOG == ["D"]
    # named in the project's settings, and a context manager: entered for
    # each call and left after it
    host.LOG.clear()
    Path("pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n'
        'call = "shelfhost:transaction"\n',
        encoding="utf-8",
    )
    calls = '{"calls": [{"path": "shelf/add", "title": "A"}, {"path": "shelf/add", "title": "B"}]}'
    code, out, _ = run(capsys, "create", calls)
    assert code == 0 and out.count("committed receipt=") == 2
    assert host.LOG == ["opened", "A", "closed", "opened", "B", "closed"]


def test_a_refusal_leaves_the_context_of_its_call_as_an_exception(host, capsys):
    """The transaction observes refusal and subsequent writes stay unstarted."""
    Path("pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n'
        'call = "shelfhost:transaction"\n',
        encoding="utf-8",
    )
    calls = '{"calls": [{"path": "shelf/add", "title": "Necronomicon"}, {"path": "shelf/add", "title": "B"}]}'
    code, out, err = run(capsys, "create", calls)
    assert (code, err) == (1, "")
    assert "[error:Forbidden] that book stays off the shelf" in out
    assert host.LOG == ["opened", "left on DispatchError"]
    assert "[2] unstarted" in out
    # a call that is refused before it is made opens nothing
    host.LOG.clear()
    assert run(capsys, "create", "shelf/add", "copies=two")[0] == 1
    assert host.LOG == []


@pytest.mark.parametrize(
    ("spec", "said"),
    [
        ("shelfhost", "call is \"<module>:<name>\"; got 'shelfhost'"),
        (
            "shelfhost:nothing",
            "call shelfhost:nothing cannot be loaded: AttributeError: module"
            " 'shelfhost' has no attribute 'nothing'",
        ),
    ],
)
def test_a_call_that_cannot_be_made_returns_1_and_runs_nothing(
    host, capsys, spec, said
):
    assert run(capsys, "--call", spec, "create", "shelf/add", "title=D") == (
        1,
        "",
        f"{said}\n",
    )


def test_a_context_failure_is_reported_without_internal_details(host, capsys):
    """Failure before entering the local context runs nothing."""
    code, out, err = run(
        capsys, "--call", "shelfhost:broken", "create", "shelf/add", "title=D"
    )
    assert code == 1 and "failed" in out and "store is closed" not in out + err
    assert not host.LOG


def test_a_broken_action_keeps_private_details_out_of_its_payload(
    host, capsys, monkeypatch
):
    """A transport renders the failure returned by the host."""

    def add(self: Any, call: Any, *, title: str) -> str:
        return str(call.table("books"))

    monkeypatch.setattr(Shelf, "show", action(GET)(add))
    Shelf.show.__doc__ = "Show."
    code, out, err = run(capsys, "get", "shelf/show", "title=D")
    assert code == 1 and "[error:Internal]" in out
    assert "AttributeError" not in out + err


def configure(request_host: str, other: str = "") -> None:
    Path("pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "shelfhost:dispatch"\n'
        f'request_host = "{request_host}"\n{other}',
        encoding="utf-8",
    )


@pytest.mark.parametrize(
    "spec", ["", "absent", "shelfhost:nothing", "shelfhost:broken", "shelfhost:log"]
)
def test_a_broken_request_factory_never_falls_back_to_local_access(host, capsys, spec):
    """Terminal help and action calls both require the selected host."""
    configure(spec)
    code, out, err = run(capsys, "create", "shelf/add", "title=D")
    assert code == 1 and not out and "request_host" in err
    assert cli.main(["help", "--exact", "shelf"]) == 1
    assert not capsys.readouterr().out and not host.LOG


def test_a_request_host_cannot_be_combined_with_a_local_context(host, capsys):
    """Reject either source of the conflict before consulting either factory."""
    host.request = lambda: host.LOG.append("called")
    configure("shelfhost:request", 'call = "shelfhost:log"')
    assert cli.main(["help"]) == 1
    assert "request_host alone" in capsys.readouterr().err
    configure("shelfhost:request")
    code, out, err = run(
        capsys, "--call", "shelfhost:log", "create", "shelf/add", "title=D"
    )
    assert code == 1 and not out and "request_host alone" in err
    assert not host.LOG


def test_each_help_request_and_batch_uses_one_scoped_host(host, capsys):
    """Filtered help and unknown-tool diagnostics cannot reveal a hidden write."""

    def factory():
        host.LOG.append("factory")
        return Host(
            lambda tool, path: tool != "create",
            lambda bound: host.LOG.append(bound.action.path),
            lambda bound: Outcome("read", "[error:NotFound] payload"),
        )

    host.request = factory
    configure("shelfhost:request")
    for args in (["help", "shelf"], ["help", "--exact", "shelf"]):
        assert cli.main(args) == 0
        text = capsys.readouterr().out
        assert "show" in text and "add" not in text
    code, text, _ = run(capsys, "create", "shelf/add", "title=D")
    assert code == 1 and "shelf/add" not in text
    code, text, _ = run(
        capsys,
        "get",
        '{"calls":[{"path":"shelf/show","book":"a"},{"path":"shelf/show","book":"b"}]}',
    )
    assert code == 0 and text.count("[error:NotFound] payload") == 2
    assert host.LOG == ["factory"] * 4 + ["shelf/show"] * 2


def test_a_large_first_reply_stays_whole_when_the_batch_fits():
    """Keep the same complete UTF-8 reply at either end of a batch."""
    from mcp_dispatch import _render

    recipe = json.dumps({"notes": "界" * 1700}, ensure_ascii=False)
    batch = [Outcome("read", recipe)] + [Outcome("read", {"n": i}) for i in range(6)]
    for results in (batch, batch[::-1]):
        shown = _render.render(results)
        assert shown.success
        assert [item["payload"] for item in shown.items] == [r.payload for r in results]
        assert recipe in shown.text and len(shown.text.encode()) <= 24_000


def test_an_oversized_batch_shares_space_left_by_shorter_replies(monkeypatch):
    """Let every call use the space released by the short replies."""
    from mcp_dispatch import _render

    monkeypatch.setattr(_render, "_DISPLAY_BYTES", 900)
    short = Outcome("read", "a" * 30)
    regular = Outcome("read", "b" * 300)
    long = Outcome("read", "c" * 1000)
    for batch in (
        [regular, long, short],
        [short, regular, long],
        [long, short, regular],
    ):
        shown = _render.render(batch)
        assert len(shown.text.encode()) <= 900
        assert shown.items[batch.index(regular)]["payload"] == regular.payload
        clipped = shown.items[batch.index(long)]["payload"]
        assert (
            clipped.startswith(
                f"[Incomplete read {batch.index(long) + 1}. Request a smaller result.]"
            )
            and len(clipped) > 400
        )


def test_large_reads_explain_how_to_recover_without_recommending_another_write():
    """Distinguish a repeatable read from the receipt of a completed write."""
    from mcp_dispatch import _render

    reads = [Outcome("read", "界" * 4500), Outcome("read", "Ω" * 6500)]
    saved = Outcome("committed", "c" * 13000, receipt="kept")
    shown = _render.render([*reads, saved])
    assert shown.success and len(shown.text.encode()) <= 24_000
    assert shown.text.count("Request this read separately.") == 2
    assert "�" not in shown.text
    for i, (read, item) in enumerate(zip(reads, shown.items[:2], strict=True), 1):
        assert item["payload"].startswith(
            f"[Incomplete read {i}. Request this read separately.]"
        )
        assert item["payload"].endswith("…")
        assert _render.render([read]).text == read.payload
    assert shown.items[2]["payload"].endswith("…")
    assert shown.items[2]["receipt"] == "kept"


def test_a_recovery_hint_must_fit_together_with_the_ellipsis():
    """Include the full notice only when the byte budget permits it."""
    from mcp_dispatch import _render

    text = "界" * 100
    notice = "[Incomplete read 1. Request this read separately.]\n"
    limit = len((notice + "…").encode())
    assert _render._shorten(text, limit, read_index=1) == notice + "…"
    short = _render._shorten(text, limit - 1, read_index=1)
    assert short.startswith("界") and short.endswith("…")
    assert len(short.encode()) < limit


def test_a_short_display_preserves_order_receipts_and_retry_advice(monkeypatch):
    """Shorten multibyte payloads before removing a single decision."""
    from mcp_dispatch import _render

    monkeypatch.setattr(_render, "_DISPLAY_BYTES", 175)
    results = [
        Outcome("committed", "界" * 1000, receipt="R1"),
        Outcome("unknown", "?" * 1000, error="Lost", retry="reconcile"),
        Outcome("unstarted"),
    ]
    shown = _render.render(results)
    assert len(shown.text.encode()) <= 175 and not shown.success
    assert '[1] committed receipt="R1" retry=none' in shown.text
    assert '[2] unknown error="Lost" retry=reconcile' in shown.text
    assert "[3] unstarted retry=none" in shown.text
    assert "…" in shown.text and "�" not in shown.text
    assert shown.items[0]["receipt"] == "R1"
    monkeypatch.setattr(_render, "_DISPLAY_BYTES", 1)
    assert _render.render(results).items[0]["payload"] == ""


def test_a_payload_that_cannot_be_rendered_never_reverses_a_write(registry):
    """Receipt handling is complete before presentation starts."""
    host = Host(
        lambda tool, path: True,
        lambda bound: None,
        lambda bound: Outcome("committed", object(), receipt="confirmed"),
    )
    args = {"path": "shelf/add", "title": "B"}
    text, ok = command.outcome(registry, "create", args, host=host)
    assert ok and "payload unavailable" in text and 'receipt="confirmed"' in text
    with pytest.raises(ValueError):
        command.answer(registry, "create", args, lambda bound: "text", host=host)
    assert (
        command.answer(
            registry, "get", {"path": "shelf/show", "book": "B"}, lambda bound: "text"
        )
        == "text"
    )


def test_render_budget_truncated_flag_single_read_notice_and_legacy_run_refusal(
    registry,
):
    """render exposes truncated flags, custom budget, single-read notices, and run DispatchError."""
    from mcp_dispatch import _render

    short = Outcome("read", "ok")
    shown_ok = _render.render([short], budget=200)
    assert shown_ok.items[0]["truncated"] is False

    big = Outcome("read", "x" * 300)
    shown_big = _render.render([big], budget=120)
    assert shown_big.items[0]["truncated"] is True
    assert shown_big.text.startswith("[Incomplete read. Request a smaller result.]\n")
    assert shown_big.text.endswith("…") and len(shown_big.text.encode()) <= 120

    with pytest.raises(ValueError, match="non-negative"):
        _render.render([short], budget=-1)

    def refusing_run(bound):
        raise DispatchError("NotFound", "gone", hint="check list")

    text, ok = command.outcome(
        registry, "get", {"path": "shelf/show", "book": "B"}, refusing_run
    )
    assert not ok and "[error:NotFound] gone\nnext: check list" in text


def test_render_sanitizes_lone_surrogates_and_command_rejects_nonfinite_json():
    """render replaces lone surrogates in text/items; command.arguments rejects non-finite JSON."""
    import json

    from mcp_dispatch import _render

    dirty = Outcome("committed", {"a": "hi\ud800there"}, receipt="R\ud8001")
    shown = _render.render([dirty])
    shown.text.encode("utf-8")
    json.dumps(shown.items, ensure_ascii=False).encode("utf-8")
    assert shown.items[0]["payload"] == {"a": "hi?there"}
    assert shown.items[0]["receipt"] == "R?1"

    for raw in (
        '{"path": "shelf/add", "x": 1e500}',
        '{"path": "shelf/add", "x": NaN}',
        '{"path": "shelf/add", "x": Infinity}',
        '{"a":' + "[" * 2000 + "]" * 2000 + "}",
    ):
        with pytest.raises(DispatchError) as exc_info:
            command.arguments([raw])
        assert exc_info.value.code == "BadInput"
