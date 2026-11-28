"""Run an assistant that has never seen a project against it, and keep what it did.

One run is one headless Claude Code session (``claude -p``) in a directory of
its own, with none of the machine's own settings, instructions, hooks or MCP
servers. What it is told about the project is passed in. The raw transcript
is kept; the counts are read from it, never from what the assistant said.

    from harness import Session, run_session, store

A kit (a project's own scenarios, starting state and judge) builds on this:
see ``guide/kit.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
RUNS = HERE / "runs"  # raw transcripts and working directories; not committed
RESULTS = HERE / "results"  # one row per run; committed

#: commands a session may run without a person there to approve them
SHELL = (
    "uv", "ls", "cat", "head", "tail", "wc", "find", "grep", "rg", "sed", "mkdir",
    "touch", "cp", "mv", "pwd", "cd", "echo", "python", "python3", "git status",
    "git diff", "tree", "which",
)  # fmt: skip
FILE_TOOLS = ("Read", "Write", "Edit", "Glob", "Grep")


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


@dataclass
class Session:
    """What one run did, read from its transcript."""

    model: str = ""
    client: str = ""
    calls: list[ToolCall] = field(default_factory=list)
    said: list[str] = field(default_factory=list)  # the assistant's own text
    result: str = ""  # its last message
    turns: int = 0
    cost_usd: float = 0.0
    seconds: float = 0.0
    tokens_in: int = 0
    tokens_out: int = 0
    ended: str = ""  # "success", or why not
    exit_code: int = 0

    def commands(self) -> list[ToolCall]:
        return [c for c in self.calls if c.name == "Bash"]

    def denied(self) -> list[ToolCall]:
        """Calls the client refused because nobody was there to approve them."""
        marks = ("requires approval", "permission", "not allowed", "was blocked")
        return [c for c in self.calls if c.error and any(m in c.output for m in marks)]


def clean_env() -> dict[str, str]:
    """The environment for a run: this one without the virtual environment
    the harness itself runs in, which would otherwise show up in every `uv`
    command of the session as a warning that names this repository."""
    return {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return ""


def read_transcript(lines: list[str]) -> Session:
    """A session from the lines of ``--output-format stream-json``."""
    session = Session()
    by_id: dict[str, ToolCall] = {}
    for line in lines:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            session.model = event.get("model", "")
            session.client = event.get("claude_code_version", "")
        elif kind == "assistant":
            for part in event.get("message", {}).get("content", []):
                if part.get("type") == "text" and part.get("text", "").strip():
                    session.said.append(part["text"])
                elif part.get("type") == "tool_use":
                    call = ToolCall(part.get("name", ""), part.get("input") or {})
                    by_id[part.get("id", "")] = call
                    session.calls.append(call)
        elif kind == "user":
            content = event.get("message", {}).get("content", [])
            for part in content if isinstance(content, list) else []:
                if part.get("type") == "tool_result":
                    found = by_id.get(part.get("tool_use_id", ""))
                    if found is not None:
                        found.output = _text(part.get("content"))
                        found.error = bool(part.get("is_error"))
        elif kind == "result":
            session.result = event.get("result") or ""
            session.turns = event.get("num_turns", 0)
            session.cost_usd = event.get("total_cost_usd", 0.0) or 0.0
            session.seconds = (event.get("duration_ms", 0) or 0) / 1000
            usage = event.get("usage") or {}
            session.tokens_in = (
                usage.get("input_tokens", 0)
                + usage.get("cache_creation_input_tokens", 0)
                + usage.get("cache_read_input_tokens", 0)
            )
            session.tokens_out = usage.get("output_tokens", 0)
            session.ended = event.get("subtype", "")
    return session


def run_session(
    prompt: str,
    cwd: Path,
    transcript: Path,
    *,
    model: str,
    told: str = "",
    max_usd: float = 2.0,
    timeout: int = 1200,
) -> Session:
    """One headless session in ``cwd``. ``told`` is what the project tells an
    assistant (its AGENTS.md), added to the client's own system prompt. The
    session has the file tools and the commands of ``SHELL``, nothing else."""
    allowed = [*FILE_TOOLS, *(f"Bash({command}:*)" for command in SHELL)]
    command = [
        "claude", "-p", prompt,
        "--model", model,
        "--safe-mode", "--strict-mcp-config", "--setting-sources", "",
        "--tools", ",".join(("Bash", *FILE_TOOLS)),
        "--allowedTools", *allowed,
        "--max-budget-usd", f"{max_usd:.2f}",
        "--output-format", "stream-json", "--verbose",
    ]  # fmt: skip
    if told:
        command += ["--append-system-prompt", told]
    started = time.monotonic()
    try:
        done = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=clean_env(),
        )
        out, code = done.stdout, done.returncode
        if done.stderr.strip():
            out += "\n" + json.dumps({"type": "stderr", "text": done.stderr[-4000:]})
    except subprocess.TimeoutExpired as late:
        out = late.stdout.decode() if isinstance(late.stdout, bytes) else ""
        out += "\n" + json.dumps({"type": "timeout", "seconds": timeout})
        code = -1
    transcript.parent.mkdir(parents=True, exist_ok=True)
    transcript.write_text(out, encoding="utf-8")
    session = read_transcript(out.splitlines())
    session.exit_code = code
    if not session.seconds:
        session.seconds = time.monotonic() - started
    if code == -1:
        session.ended = "timeout"
    return session


def texts_hash(*files: Path) -> str:
    """One short hash for the texts a run was given, so that runs on the same
    texts can be put together and runs on changed texts told apart."""
    digest = hashlib.sha256()
    for file in files:
        digest.update(file.read_bytes())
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


def store(name: str, row: dict[str, Any]) -> None:
    """Add one run's row to ``results/<name>.jsonl``."""
    RESULTS.mkdir(exist_ok=True)
    with (RESULTS / f"{name}.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(row, ensure_ascii=False) + "\n")


def counts(session: Session) -> dict[str, Any]:
    """What every kit stores about a session."""
    row = asdict(session)
    for key in ("calls", "said", "result"):
        row.pop(key)
    row["tool_calls"] = len(session.calls)
    row["tool_errors"] = len([c for c in session.calls if c.error])
    row["denied"] = len(session.denied())
    row["cost_usd"] = round(session.cost_usd, 4)
    row["seconds"] = round(session.seconds, 1)
    return row
