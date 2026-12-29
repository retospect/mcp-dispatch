"""The trial runner: what it asks the client for, what it reads from a
transcript, and when it ends a session. No model is called: a script stands
in for the client."""

from __future__ import annotations

import json
import stat
from dataclasses import replace
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import pytest

from mcp_dispatch import trials


def event(kind: str, **rest: object) -> str:
    return json.dumps({"type": kind, **rest}, separators=(",", ":"))


def asks(tool: str, call_id: str, **arguments: object) -> str:
    part = {"type": "tool_use", "id": call_id, "name": tool, "input": arguments}
    usage = {"input_tokens": 10, "cache_read_input_tokens": 90, "output_tokens": 5}
    return event("assistant", message={"content": [part], "usage": usage})


def answers(call_id: str, text: str, error: bool = False) -> str:
    part = {
        "type": "tool_result",
        "tool_use_id": call_id,
        "content": [{"type": "text", "text": text}],
        "is_error": error,
    }
    return event("user", message={"content": [part]})


TRANSCRIPT = [
    event("system", subtype="init", model="haiku-x", session_id="s-1"),
    asks("mcp__notes__get", "a", path="notes/start"),
    answers("a", "Account: @ada"),
    asks("mcp__notes__create", "b", path="notes/put"),
    answers("b", "[error:BadInput] notes/put: `text` is missing"),
    event("assistant", message={"content": [{"type": "text", "text": "Done."}]}),
    event(
        "result",
        subtype="success",
        result="Done.",
        num_turns=3,
        total_cost_usd=0.0123,
        duration_ms=4200,
        usage={"input_tokens": 300, "output_tokens": 40},
        session_id="s-1",
    ),
]


def test_a_transcript_is_read_into_its_calls_and_counts():
    """The result supplies totals while individual calls retain their answers."""
    session = trials.read_transcript(TRANSCRIPT)
    assert (session.model, session.id, session.ended) == ("haiku-x", "s-1", "success")
    assert [(c.tool, c.input) for c in session.served()] == [
        ("get", {"path": "notes/start"}),
        ("create", {"path": "notes/put"}),
    ]
    assert [c.refused for c in session.calls] == [False, True]
    assert session.said == ["Done."] and session.result == "Done."
    assert (session.turns, session.cost_usd, session.seconds) == (3, 0.0123, 4.2)
    assert (session.tokens_in, session.tokens_out) == (300, 40)
    row = trials.counts(session)
    assert (row["tool_calls"], row["refused"], row["tool_errors"]) == (2, 1, 0)
    assert "calls" not in row and "said" not in row and "id" not in row


def test_a_session_that_was_stopped_has_the_tokens_of_its_messages():
    """A partial run can end before the client reports its usage."""
    session = trials.read_transcript([*TRANSCRIPT[:3], event("stopped", after=1)])
    assert session.ended == "stopped" and session.cost_usd == 0.0
    assert (session.tokens_in, session.tokens_out) == (100, 5)
    # a line that is no JSON object is passed over
    assert trials.read_transcript(["", "not json", "[1]"]).calls == []


def test_answers_are_matched_by_id_even_when_their_order_changes() -> None:
    """Ignore unrelated messages and retain the original call order and usage."""
    content = [
        {"type": "text", "text": "Other message"},
        {"type": "tool_result", "tool_use_id": "unknown", "content": "stale"},
        {"type": "tool_result", "tool_use_id": "b", "content": "second"},
        {"type": "tool_result", "tool_use_id": "c", "content": None},
    ]
    lines = [
        asks("Bash", "a", command="pwd"),
        asks("Read", "b"),
        asks("Read", "c"),
        event("assistant", message={"content": [{"type": "text", "text": "  "}]}),
        event("user", message={"content": "ordinary text"}),
        event("user", message={"content": content}),
        answers("a", "permission denied", error=True),
        event("result", subtype="success", usage={}),
    ]
    session = trials.read_transcript(lines)
    assert session.said == []
    assert [call.output for call in session.calls] == [
        "permission denied",
        "second",
        "",
    ]
    assert session.commands() == session.denied() == [session.calls[0]]
    assert (session.tokens_in, session.tokens_out) == (300, 15)


def test_a_tools_own_name_is_without_the_clients_prefix():
    """Only server tools have a prefix to strip."""
    assert trials.ToolCall("mcp__notes__get", {}).tool == "get"
    assert trials.ToolCall("mcp__my_notes__share", {}).tool == "share"
    assert trials.ToolCall("Bash", {"command": "ls"}).tool == "Bash"
    assert trials.ToolCall("Bash", {"command": "ls"}).command == "ls"


def test_a_coding_session_has_the_file_tools_and_the_listed_commands():
    """The default client may run only the approved shell commands."""
    settings = trials.Client(model="haiku", told="AGENTS.md says ...")
    words = trials.command("add a plugin", client=settings)
    assert words[:5] == ["claude", "-p", "add a plugin", "--model", "haiku"]
    assert words[words.index("--max-budget-usd") + 1] == "2.00"
    assert settings.limits == trials.Limits(stop_after=None, timeout=1200)
    assert words[words.index("--tools") + 1] == "Bash,Read,Write,Edit,Glob,Grep"
    allowed = words[words.index("--allowedTools") + 1 : words.index("--max-budget-usd")]
    assert "Read" in allowed and "Bash(uv:*)" in allowed and "Bash" not in allowed
    assert words[-2:] == ["--append-system-prompt", "AGENTS.md says ..."]
    # nothing of the machine: no settings, no instructions, no servers of its own
    for word in ("--safe-mode", "--strict-mcp-config"):
        assert word in words
    assert words[words.index("--setting-sources") + 1] == ""
    assert "--mcp-config" not in words


def test_a_chat_session_has_the_tools_of_its_servers_and_nothing_else():
    """Keep the server enabled while excluding the machine's settings."""
    words = trials.command(
        "remember this",
        client=trials.Client(
            model="haiku", system="You are talking with Ada.", tools=(), resume="s-1"
        ),
        mcp_config=Path("/tmp/servers.json"),
        servers=("notes",),
    )
    assert words[words.index("--tools") + 1] == ""
    allowed = words[words.index("--allowedTools") + 1 : words.index("--max-budget-usd")]
    assert allowed == ["mcp__notes__*"]
    assert words[words.index("--mcp-config") + 1] == "/tmp/servers.json"
    assert words[words.index("--system-prompt") + 1] == "You are talking with Ada."
    assert words[-2:] == ["--resume", "s-1"]
    assert "--append-system-prompt" not in words
    # the client's safe mode would switch the session's own servers off too;
    # the machine's settings and servers are kept out all the same
    assert "--safe-mode" not in words and "--strict-mcp-config" in words
    assert words[words.index("--setting-sources") + 1] == ""


def test_reusing_client_settings_preserves_the_original_tool_permissions() -> None:
    """Changing input lists or another run's deadline cannot alter a preview."""
    tools = ["Bash", "Read"]
    shell = ["pwd"]
    settings = trials.Client(model="test", tools=tools, shell=shell)
    preview = trials.command("task", client=settings)
    tools.remove("Read")
    shell.append("ls")
    shorter = replace(settings, limits=trials.Limits(timeout=5))
    assert settings.limits.timeout == 1200
    assert trials.command("task", client=settings) == preview
    assert trials.command("task", client=shorter) == preview
    allowed = preview[
        preview.index("--allowedTools") + 1 : preview.index("--max-budget-usd")
    ]
    assert allowed == ["Read", "Bash(pwd:*)"]


@pytest.fixture
def fake_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A `claude` on the PATH that prints a transcript, slowly if asked to,
    and keeps the servers it was given."""
    lines = tmp_path / "lines"
    lines.write_text("\n".join(TRANSCRIPT) + "\n", encoding="utf-8")
    script = tmp_path / "bin" / "claude"
    script.parent.mkdir()
    script.write_text(
        "#!/bin/sh\n"
        'for word in "$@"; do\n'
        f'  if [ "$last" = "--mcp-config" ]; then cp "$word" {tmp_path}/servers; fi\n'
        '  last="$word"\n'
        "done\n"
        f'while read -r line; do echo "$line"; sleep "${{SLOW:-0}}"; done < {lines}\n',
        encoding="utf-8",
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{script.parent}:/usr/bin:/bin")
    return tmp_path


@pytest.mark.contract
def test_a_run_keeps_its_transcript_and_hands_over_the_servers(fake_client):
    """A completed run preserves the stream verbatim and passes the server config."""
    kept = fake_client / "runs" / "one.jsonl"
    server = {"type": "http", "url": "http://127.0.0.1:1/mcp"}
    session = trials.run_session(
        "remember this",
        fake_client,
        kept,
        client=trials.Client(model="haiku", tools=()),
        mcp={"notes": server},
    )
    assert (session.ended, session.exit_code) == ("success", 0)
    assert len(session.calls) == 2
    assert kept.read_text("utf-8").splitlines() == TRANSCRIPT
    assert json.loads((fake_client / "servers").read_text("utf-8")) == {
        "mcpServers": {"notes": server}
    }


@pytest.mark.contract
def test_a_run_can_be_ended_after_its_first_answered_call(fake_client, monkeypatch):
    """Keep the first answer and record where the runner stopped."""
    monkeypatch.setenv("SLOW", "0.2")
    kept = fake_client / "one.jsonl"
    session = trials.run_session(
        "remember this",
        fake_client,
        kept,
        client=trials.Client(
            model="haiku", tools=(), limits=trials.Limits(stop_after=1)
        ),
    )
    assert session.ended == "stopped"
    assert [c.tool for c in session.calls] == ["get"]
    assert session.calls[0].output == "Account: @ada"
    assert json.loads(kept.read_text("utf-8").splitlines()[-1]) == {
        "type": "stopped",
        "after": 1,
    }


@pytest.mark.contract
def test_a_run_that_takes_too_long_is_ended_and_says_so(fake_client, monkeypatch):
    """An expired deadline produces a timeout record and a distinct exit code."""
    monkeypatch.setenv("SLOW", "5")
    session = trials.run_session(
        "remember this",
        fake_client,
        fake_client / "one.jsonl",
        client=trials.Client(model="haiku", limits=trials.Limits(timeout=1)),
    )
    assert (session.ended, session.exit_code) == ("timeout", -1)


def test_a_failed_client_keeps_its_status_and_the_tail_of_stderr(
    tmp_path: Path,
) -> None:
    """A client failure can still leave useful output and diagnostics."""
    kept = tmp_path / "run.jsonl"
    with patch("mcp_dispatch.trials.subprocess.Popen") as start:
        process = start.return_value
        process.stdout = StringIO("\n".join(TRANSCRIPT[:3]) + "\n")
        process.stderr = StringIO("skip" + "x" * 4000)
        process.wait.return_value = 7
        settings = trials.Client(model="test", limits=trials.Limits(stop_after=2))
        session = trials.run_session("task", tmp_path, kept, client=settings)
    assert session.id == "s-1"
    assert session.exit_code == 7
    *lines, last = kept.read_text(encoding="utf-8").splitlines()
    assert lines == TRANSCRIPT[:3]
    assert json.loads(last) == {"type": "stderr", "text": "x" * 4000}


def test_the_server_file_is_removed_even_when_launch_fails(tmp_path: Path) -> None:
    """Pass all options to the client and clean up its temporary file on error."""
    kept = tmp_path / "run.jsonl"
    settings = trials.Client(
        model="test",
        system="chat",
        told="rules",
        tools=("Bash",),
        shell=("pwd",),
        resume="s-2",
        max_usd=1.5,
    )
    with patch(
        "mcp_dispatch.trials.subprocess.Popen", side_effect=FileNotFoundError
    ) as start:
        with pytest.raises(FileNotFoundError):
            trials.run_session(
                "task", tmp_path, kept, client=settings, mcp={"notes": {}}
            )
    words = start.call_args.args[0]
    config = Path(words[words.index("--mcp-config") + 1])
    assert words == trials.command(
        "task", client=settings, mcp_config=config, servers=("notes",)
    )
    assert words[words.index("--max-budget-usd") + 1] == "1.50"
    assert words[-6:] == [
        "--system-prompt",
        "chat",
        "--append-system-prompt",
        "rules",
        "--resume",
        "s-2",
    ]
    assert start.call_args.kwargs["cwd"] == tmp_path
    assert start.call_args.kwargs["start_new_session"] is True
    assert not config.exists()
    assert not kept.exists()


def test_rows_are_added_to_a_file_and_texts_have_one_hash(tmp_path):
    """Results accumulate in order and identical text hashes the same across inputs."""
    file = tmp_path / "results" / "kit.jsonl"
    trials.store(file, {"run": 1})
    trials.store(file, {"run": 2, "said": "é"})
    assert [json.loads(x) for x in file.read_text("utf-8").splitlines()] == [
        {"run": 1},
        {"run": 2, "said": "é"},
    ]
    text = tmp_path / "guide.md"
    text.write_text("a guide", encoding="utf-8")
    assert trials.texts_hash(text, "a description") == trials.texts_hash(
        "a guide", "a description"
    )
    assert trials.texts_hash("a guide") != trials.texts_hash("another")
    assert len(trials.texts_hash("a guide")) == 12


def test_tool_call_refused_detects_v1_single_and_batch_refusals():
    """ToolCall.refused matches envelope refusals without matching payload prose."""
    assert trials.ToolCall("mcp__s__get", {}, output="[error:NotFound] nope").refused
    assert trials.ToolCall(
        "mcp__s__create",
        {},
        output='custom body\n[1] refused error="BadInput" retry=fix',
    ).refused
    assert trials.ToolCall(
        "mcp__s__get",
        {},
        output='[1] read retry=none\nok\n\n[2] refused error="Conflict" retry=reread',
    ).refused
    assert trials.ToolCall(
        "mcp__s__create",
        {},
        output='[1] failed error="Unavailable" retry=replay\nerr\n\n[2] refused error="BadInput" retry=fix',
    ).refused
    assert not trials.ToolCall(
        "mcp__s__create", {}, output='saved\n[1] committed receipt="r1" retry=none'
    ).refused
    assert not trials.ToolCall(
        "mcp__s__get", {}, output="The book says the offer was refused."
    ).refused
    # Prose inside a successful read payload mentioning [1] refused must NOT match
    assert not trials.ToolCall(
        "mcp__s__get",
        {},
        output="Minutes:\n[1] refused the proposal\nNext item.",
    ).refused
    assert not trials.ToolCall(
        "mcp__s__get",
        {},
        output='Log excerpt:\n\n[2] refused error="BadInput" retry=fix\nend of log',
    ).refused
    assert not trials.ToolCall("mcp__s__get", {}, output="").refused


def test_custom_runner_adapter_executes_non_claude_sessions(tmp_path: Path):
    """Client.runner delegates run_session cleanly to a custom client adapter."""
    seen: dict[str, object] = {}

    class StubRunner:
        def run(
            self,
            prompt: str,
            cwd: Path,
            transcript: Path,
            *,
            client: trials.Client,
            mcp: dict[str, dict[str, object]] | None = None,
        ) -> trials.Session:
            seen.update(
                prompt=prompt,
                cwd=cwd,
                transcript=transcript,
                model=client.model,
                mcp=mcp,
            )
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text('{"runner":"stub"}\n', encoding="utf-8")
            return trials.Session(model=client.model, client="stub-1", ended="success")

    kept = tmp_path / "runs" / "stub.jsonl"
    client = trials.Client(model="codex-test", runner=StubRunner())
    session = trials.run_session(
        "hello",
        tmp_path,
        kept,
        client=client,
        mcp={"demo": {"url": "http://127.0.0.1"}},
    )
    assert (session.model, session.client, session.ended) == (
        "codex-test",
        "stub-1",
        "success",
    )
    assert seen["prompt"] == "hello" and seen["cwd"] == tmp_path
    assert kept.read_text(encoding="utf-8") == '{"runner":"stub"}\n'
