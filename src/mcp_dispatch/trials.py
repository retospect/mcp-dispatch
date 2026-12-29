"""Run an assistant that has never seen a project against it, and keep what
it did.

One run is one headless Claude Code session (``claude -p``) with none of the
machine's own settings, instructions, hooks or MCP servers. What it is told
and which tools it has is passed in: the file tools and a shell for an
assistant that writes code, or the tools of one MCP server and nothing else
for an assistant that uses a host. The raw transcript is kept; the counts
are read from it, never from what the assistant said.

    from mcp_dispatch.trials import Client, Limits, Session, run_session, store

A kit (a project's own scenarios, starting state and judge) builds on this.
A text that an assistant reads before it acts is tried here before it ships:
the arms of a comparison run interleaved in one batch, because the same text
gives different counts at different hours.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

#: commands a session with a shell may run without a person there to approve them
SHELL = (
    "uv", "ls", "cat", "head", "tail", "wc", "find", "grep", "rg", "sed", "mkdir",
    "touch", "cp", "mv", "pwd", "cd", "echo", "python", "python3", "git status",
    "git diff", "tree", "which",
)  # fmt: skip
FILE_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep")
#: the tools of a session that writes code
CODING = ("Bash", *FILE_TOOLS)
_MCP = "mcp__"
_DECISION_TAIL = (
    r'(?: receipt="(?:\\.|[^"\\])*")?(?: error="(?:\\.|[^"\\])*")?'
    r" retry=(?:none|fix|reread|reconcile|replay)"
)
_BATCH_FIRST = re.compile(
    rf"^\[1\] (?:read|committed|refused|failed|unknown|unstarted){_DECISION_TAIL}$"
)
_SINGLE_REFUSED = re.compile(rf"^\[1\] refused{_DECISION_TAIL}$")
_BATCH_REFUSED = re.compile(rf"(?:^|\n\n)\[\d+\] refused{_DECISION_TAIL}(?:\n|$)")


class Runner(Protocol):
    """Client adapter that executes a trial session for :func:`run_session`."""

    def run(
        self,
        prompt: str,
        cwd: Path,
        transcript: Path,
        *,
        client: Client,
        mcp: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> Session:
        """Execute one session and return the parsed :class:`Session`."""
        ...


@dataclass(frozen=True)
class Limits:
    """Stop after this many answered calls or when the timeout in seconds expires."""

    stop_after: int | None = None
    timeout: int = 1200


@dataclass(frozen=True)
class Client:
    """Settings shared by a command preview and the session it starts.

    ``system`` replaces the client's system prompt. ``told`` adds the project's
    instructions to that prompt. By default ``tools`` includes file tools and
    Bash with the commands in ``shell``. Use ``tools=()`` to disable built-ins.
    Set ``resume`` to a previous session's ``id`` for the next turn.
    """

    model: str
    told: str = ""
    system: str | None = None
    tools: Sequence[str] = CODING
    shell: Sequence[str] = SHELL
    resume: str | None = None
    max_usd: float = 2.0
    limits: Limits = Limits()
    runner: Runner | None = None

    def __post_init__(self) -> None:
        # A caller may reuse and edit a list between trials.
        object.__setattr__(self, "tools", tuple(self.tools))
        object.__setattr__(self, "shell", tuple(self.shell))


@dataclass
class ToolCall:
    name: str
    input: dict[str, Any]
    output: str = ""
    error: bool = False

    @property
    def command(self) -> str:
        """The shell command of a Bash call; empty for any other tool."""
        return str(self.input.get("command", "")) if self.name == "Bash" else ""

    @property
    def tool(self) -> str:
        """The tool's own name: for a tool of an MCP server, without the
        client's prefix (``mcp__<server>__``)."""
        if self.name.startswith(_MCP):
            return self.name[len(_MCP) :].partition("__")[2]
        return self.name

    @property
    def refused(self) -> bool:
        """The host answered with a refusal (``[error:Code]`` or ``[N] refused``)."""
        text = self.output.strip()
        if not text:
            return False
        if text.startswith("[error:"):
            return True
        lines = text.splitlines()
        if _SINGLE_REFUSED.match(lines[-1]):
            return True
        return bool(_BATCH_FIRST.match(lines[0]) and _BATCH_REFUSED.search(text))


@dataclass
class Session:
    """What one run did, read from its transcript."""

    model: str = ""
    client: str = ""
    id: str = ""  # to go on with the same conversation (``resume``)
    calls: list[ToolCall] = field(default_factory=list)
    said: list[str] = field(default_factory=list)  # the assistant's own text
    result: str = ""  # its last message
    turns: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    ended: str = ""  # "success", "stopped" (by ``stop_after``), or why not
    exit_code: int = 0

    def commands(self) -> list[ToolCall]:
        return [c for c in self.calls if c.name == "Bash"]

    def served(self) -> list[ToolCall]:
        """The calls that went to an MCP server, in order."""
        return [c for c in self.calls if c.name.startswith(_MCP)]

    def denied(self) -> list[ToolCall]:
        """Calls the client refused because nobody was there to approve them."""
        marks = ("requires approval", "permission", "not allowed", "was blocked")
        return [c for c in self.calls if c.error and any(m in c.output for m in marks)]


def clean_env() -> dict[str, str]:
    """The environment for a run: this one without the virtual environment
    the kit itself runs in, which would otherwise show up in every `uv`
    command of the session as a warning that names the kit's project."""
    return {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return ""


def _tokens(usage: Mapping[str, Any]) -> tuple[int, int]:
    read = (
        usage.get("input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
    )
    return read, usage.get("output_tokens", 0)


def _events(lines: Sequence[str]) -> Iterator[dict[str, Any]]:
    """Skip client chatter and JSON values that aren't events."""
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            yield event


def _assistant_message(
    message: Mapping[str, Any], session: Session, by_id: dict[str, ToolCall]
) -> tuple[int, int]:
    """Record calls in request order and keep usage in case no result arrives."""
    usage = _tokens(message.get("usage") or {})
    for part in message.get("content", []):
        if part.get("type") == "text" and part.get("text", "").strip():
            session.said.append(part["text"])
        elif part.get("type") == "tool_use":
            call = ToolCall(part.get("name", ""), part.get("input") or {})
            by_id[part.get("id", "")] = call
            session.calls.append(call)
    return usage


def _tool_results(message: Mapping[str, Any], by_id: Mapping[str, ToolCall]) -> None:
    """Attach answers to their original calls even when they arrive out of order."""
    content = message.get("content", [])
    if not isinstance(content, list):
        return
    for part in content:
        if part.get("type") == "tool_result":
            found = by_id.get(part.get("tool_use_id", ""))
            if found is not None:
                found.output = _text(part.get("content"))
                found.error = bool(part.get("is_error"))


def read_transcript(lines: Sequence[str]) -> Session:
    """A session from the lines of ``--output-format stream-json``."""
    session = Session()
    by_id: dict[str, ToolCall] = {}
    seen_in = seen_out = 0
    for event in _events(lines):
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            session.model = event.get("model", "")
            session.client = event.get("claude_code_version", "")
            session.id = event.get("session_id", "")
        elif kind == "assistant":
            read, written = _assistant_message(event.get("message", {}), session, by_id)
            seen_in += read
            seen_out += written
        elif kind == "user":
            _tool_results(event.get("message", {}), by_id)
        elif kind == "result":
            session.result = event.get("result") or ""
            session.turns = event.get("num_turns", 0)
            session.cost_usd = event.get("total_cost_usd", 0.0) or 0.0
            session.seconds = (event.get("duration_ms", 0) or 0) / 1000
            session.tokens_in, session.tokens_out = _tokens(event.get("usage") or {})
            session.ended = event.get("subtype", "")
            session.id = event.get("session_id", "") or session.id
        elif kind in ("stopped", "timeout"):
            session.ended = kind
    if not session.tokens_in and not session.tokens_out:
        session.tokens_in, session.tokens_out = seen_in, seen_out
    return session


def command(
    prompt: str,
    *,
    client: Client,
    mcp_config: Path | None = None,
    servers: Sequence[str] = (),
) -> list[str]:
    """Build the command for one session with the given client settings."""
    allowed = [t for t in client.tools if t != "Bash"]
    if "Bash" in client.tools:
        allowed += [f"Bash({one}:*)" for one in client.shell]
    allowed += [f"{_MCP}{server}__*" for server in servers]
    words = [
        "claude", "-p", prompt,
        "--model", client.model,
        "--strict-mcp-config", "--setting-sources", "",
        "--tools", ",".join(client.tools),
        "--allowedTools", *allowed,
        "--max-budget-usd", f"{client.max_usd:.2f}",
        "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    if mcp_config is not None:
        words += ["--mcp-config", str(mcp_config)]
    else:
        # everything of the machine's own switched off; it would switch off
        # the servers a session is given, too
        words.append("--safe-mode")
    if client.system is not None:
        words += ["--system-prompt", client.system]
    if client.told:
        words += ["--append-system-prompt", client.told]
    if client.resume:
        words += ["--resume", client.resume]
    return words


def _end(process: subprocess.Popen[str], how: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, how)


def _capture(process: subprocess.Popen[str], stop_after: int | None) -> list[str]:
    """Keep the original stream through the line containing the last answer."""
    assert process.stdout is not None
    lines: list[str] = []
    answered = 0
    for line in process.stdout:
        lines.append(line.rstrip("\n"))
        if stop_after is None or '"tool_result"' not in line:
            continue
        answered += line.count('"type":"tool_result"') or 1
        if answered >= stop_after:
            _end(process, signal.SIGTERM)
            lines.append(json.dumps({"type": "stopped", "after": answered}))
            break
    return lines


def _monitor(words: list[str], cwd: Path, limits: Limits) -> tuple[list[str], int]:
    """Drain stderr while reading stdout, with a deadline for the whole group."""
    process = subprocess.Popen(
        words,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=clean_env(),
        start_new_session=True,
    )
    errors: list[str] = []
    assert process.stderr is not None
    stderr = process.stderr
    reader = threading.Thread(target=lambda: errors.append(stderr.read()), daemon=True)
    reader.start()
    watchdog = threading.Timer(limits.timeout, _end, (process, signal.SIGKILL))
    watchdog.start()
    try:
        lines = _capture(process, limits.stop_after)
        code = process.wait()
    finally:
        late = not watchdog.is_alive() and watchdog.finished.is_set()
        watchdog.cancel()
    reader.join(timeout=5)
    if errors and errors[0].strip():
        lines.append(json.dumps({"type": "stderr", "text": errors[0][-4000:]}))
    if late and code != 0 and not any('"type":"stopped"' in x for x in lines[-1:]):
        lines.append(json.dumps({"type": "timeout", "seconds": limits.timeout}))
        code = -1
    return lines, code


def run_session(
    prompt: str,
    cwd: Path,
    transcript: Path,
    *,
    client: Client,
    mcp: Mapping[str, Mapping[str, Any]] | None = None,
) -> Session:
    """Run one headless session in ``cwd`` and write its stream to ``transcript``.

    ``client`` supplies the model, tools, instructions, budget and stopping
    limits. Set ``limits=Limits(stop_after=1)`` on the client to observe the
    first answered call. ``mcp`` maps each server name to its client
    configuration, e.g. ``{"notes": {"type": "http", "url":
    "http://127.0.0.1:8787/mcp"}}``. Every tool of those servers may be called.
    """
    if client.runner is not None:
        return client.runner.run(prompt, cwd, transcript, client=client, mcp=mcp)
    config = None
    if mcp:
        handle, name = tempfile.mkstemp(prefix="mcp-", suffix=".json")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"mcpServers": dict(mcp)}, out)
        config = Path(name)
    words = command(prompt, client=client, mcp_config=config, servers=tuple(mcp or ()))
    started = time.monotonic()
    try:
        lines, code = _monitor(words, cwd, client.limits)
    finally:
        if config is not None:
            config.unlink(missing_ok=True)
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    session = read_transcript(lines)
    session.exit_code = code
    if not session.seconds:
        session.seconds = time.monotonic() - started
    return session


def texts_hash(*texts: Path | str) -> str:
    """One short hash for the texts a run was given, so that runs on the same
    texts can be put together and runs on changed texts told apart. A
    ``Path`` stands for the file's content."""
    digest = hashlib.sha256()
    for text in texts:
        digest.update(
            text.read_bytes() if isinstance(text, Path) else text.encode("utf-8")
        )
    return digest.hexdigest()[:12]


def commit(repo: Path) -> str:
    """The commit a run was made at, with ``+`` when the tree had changes."""

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True
        )
        return done.stdout.strip()

    head = git("rev-parse", "--short", "HEAD") or "none"
    return head + ("+" if git("status", "--porcelain") else "")


def store(file: Path, row: Mapping[str, Any]) -> None:
    """Add one run's row to a file of rows (JSON lines)."""
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")


def counts(session: Session) -> dict[str, Any]:
    """What every kit stores about a session."""
    row = asdict(session)
    for key in ("calls", "said", "result", "id"):
        row.pop(key)
    row["tool_calls"] = len(session.calls)
    row["tool_errors"] = len([c for c in session.calls if c.error])
    row["refused"] = len([c for c in session.calls if c.refused])
    row["denied"] = len(session.denied())
    row["cost_usd"] = round(session.cost_usd, 4)
    row["seconds"] = round(session.seconds, 1)
    return row
