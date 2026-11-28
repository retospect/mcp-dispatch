# Trials

The texts of this library are read by an assistant that acts on them: the guides, the check's messages, the help, the tools' descriptions. A text is not reviewed into shape, it is tried: fresh assistants get it and what they do is counted. A changed text is judged against the text it replaces, in the same batch.

```
uv run python trials/guide/kit.py --models haiku sonnet --scenarios stock bookings --runs 3
uv run python trials/guide/kit.py --arms <ref> <ref> --models haiku sonnet --runs 6
```

A batch costs money on the account `claude` is signed in to. The sums below say how much.

## What is here

- `harness.py`: one run is one headless Claude Code session (`claude -p`) in a directory of its own, with none of the machine's settings, instructions, hooks or MCP servers. The transcript is kept; every count is read from it or from the state the run left, never from what the assistant said.
- `guide/kit.py`: the trial of the guide. `guide/template/` is a small host without a plugin; `guide/reference/` is a plugin that passes, for the library's own tests. An assistant never sees either: a run gets a copy of the template outside this repository, with a wheel of the library installed.
- `results/guide.jsonl`: one row per run, committed. `runs/`: transcripts and what each run left, not committed.

## The trial of the guide

**Question.** Can an assistant that has never seen mcp-dispatch add a plugin with an action and a how-to to a project, with nothing but the one line in the project's `AGENTS.md` that names `mcp-dispatch guide`?

**A run.** One request, as a person would make it (`SCENARIOS` in `kit.py`): `stock` asks for one action and one how-to; `bookings` for four actions, one of which cannot be undone, a search and a how-to.

**An arm** is a git ref of this repository: the library, its guides and its messages as committed there, built into a wheel. The arms of a batch run interleaved.

**Judged from what the run left** (`judge`): `mcp-dispatch check` passes, a package with an action and a skill exists, and every action's own example call runs against an empty store. That is `done`.

**Counted from the transcript** (`read`): whether the guide was read before code was written; every problem a check or an update named after code was written, and its kind (`problem_kinds`); how often the check ran; whether the assistant opened the library's own files; turns, cost, time. `clean` is `done` with no problem ever named: the guide alone was enough.

## Results

### Pilot, 28 Nov 2026 (batch `20261128T205832`)

Four runs on the working tree before anything was committed, one per model and scenario, to see that the kit works and what a run costs.

| Scenario | Model | Done | Guide before code | Checks | Problems named | Turns | Cost | Time |
|---|---|---|---|---|---|---|---|---|
| stock | Sonnet 5.5 | yes | yes | 1 | 0 | 9 | $0.09 | 30 s |
| stock | Haiku 5.5 | yes | yes | 4 | 1 | 14 | $0.01 | 44 s |
| bookings | Sonnet 5.5 | yes | yes | 1 | 0 | 12 | $0.14 | 45 s |
| bookings | Haiku 5.5 | yes | yes | 4 | 1 | 16 | $0.01 | 67 s |

- All four finished, read the guide before they wrote code, and never opened the library's files. No docstring was refused in any run.
- Both Haiku runs wrote a blank for a number in a skill's example call, `"count": <how many>`, which is not JSON. The update refused to write the index and named the file; both corrected it. The guide said only that "a string value may be a blank in angle brackets", and the message showed the first 80 characters of the call, which ended before the blank.
- The rows of the pilot count the line "nothing was written:" as a problem of its own; the kit has since been changed to count the lines under it.
