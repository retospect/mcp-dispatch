# Trials

The texts of this library are read by an assistant that acts on them: the guides, the check's messages, the help, the tools' descriptions. A text is not reviewed into shape, it is tried: fresh assistants get it and what they do is counted. A changed text is judged against the text it replaces, in the same batch.

```
uv run python trials/guide/kit.py --models haiku sonnet --scenarios stock bookings --runs 3
uv run python trials/guide/kit.py --arms <ref> <ref> --models haiku sonnet --scenarios stock bookings --runs 6
uv run python trials/guide/kit.py --table <batch>        # a batch by arm and model
```

A batch costs money on the account `claude` is signed in to. The sums below say how much.

## What is here

- The runner is in the package, `src/mcp_dispatch/trials.py`, so that a project that builds on the library can write its own kit: one run is one headless Claude Code session (`claude -p`) in a directory of its own, with none of the machine's settings, instructions, hooks or MCP servers. The transcript is kept; every count is read from it or from the state the run left, never from what the assistant said.
- `guide/kit.py`: the trial of the guide. `guide/template/` is a small host without a plugin; `guide/reference/` is a plugin that passes, for the library's own tests. An assistant never sees either: a run gets a copy of the template outside this repository, with a wheel of the library installed.
- Keep trial output under the ignored `runs/` directory. The kit writes one row per run to `runs/guide.jsonl`. Keep transcripts and reports out of Git and distribution archives. Historical rows through 1.0.0 remain available with `git show v1.0.0:trials/results/guide.jsonl`.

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

### Round one, 28 Nov 2026 (batch `20261128T223122`): how a blank is written, and a guide whose example passes

Two arms, interleaved, 12 runs per arm and model (6 per scenario), Claude Code 2.1.326.

- **Control, `3a455e9`:** the guide as the pilot had it. It said "a string value may be a blank in angle brackets"; its example skill began with a comment line and named actions the guide never defined; the check showed the first 80 characters of an example that is not JSON.
- **Candidate, `6e691dd`:** the guide says a blank is a string, quotes included, and that a number has none (`"count": 5`, never `"count": <how many>`); its code blocks make one plugin that passes the check with its skill; the check shows the whole example, where reading stopped and, at a blank, what to write. The commit also holds a few fixes that no run of this trial reaches (a default of inf, a method that yields).

| Arm | Model | Runs | Done | Clean | Guide first | header | no plugin | not JSON | Checks | Turns | Cost | Time |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| control | Haiku 5.5 | 12 | 12 | 5 | 12 | 1 | 0 | 7 | 2.3 | 16.7 | $0.013 | 58 s |
| control | Sonnet 5.5 | 12 | 12 | 11 | 12 | 0 | 1 | 0 | 1.3 | 10.3 | $0.112 | 38 s |
| candidate | Haiku 5.5 | 12 | 12 | 12 | 12 | 0 | 0 | 0 | 2.3 | 14.2 | $0.012 | 56 s |
| candidate | Sonnet 5.5 | 12 | 12 | 12 | 12 | 0 | 0 | 0 | 1.2 | 10.6 | $0.124 | 41 s |

The columns `header`, `no plugin` and `not JSON` count the runs in which a check named a problem of that kind. Checks, turns, cost and time are means per run. The batch cost $3.13 and took ten minutes, four runs at a time.

- **Every run finished, in both arms:** 48 of 48 left a plugin with an action and a skill that passes the check and whose example calls run, and all 48 read the guide before they wrote code.
- **Clean runs: 16 of 24 on the control, 24 of 24 on the candidate** (Fisher's exact test, two-sided, p = 0.004). On Haiku 5 of 12 against 12 of 12 (p = 0.005).
- **The blank for a number is gone.** On the control, 7 of 12 Haiku runs wrote `"count": <the number>` or the like in a skill, were told it is not JSON and corrected it. On the candidate, none of 24 runs did. So the sentence in the guide did it: no candidate run ever saw the new message of the check, which is therefore still untried.
- **The comment line was copied once.** One control run began its skill file with the `<!-- ... -->` line of the guide's example and was told the file does not start with a header.
- **One Sonnet run on the control ran the check before it had listed the entry point** and was told that no plugin was found. That message is the same in both arms.
- **The first check after code was written passed in 17 of 24 control runs and in 24 of 24 candidate runs.** Runs that opened the library's own files: 6 on the control, 2 on the candidate, all Haiku.
- **Cost and time did not differ** between the arms: a Haiku run costs about a cent and takes a minute, a Sonnet run 12 cents and 40 seconds.

What this does not show: both scenarios ask for a skill with a count or an hour in it, which is where a blank for a number comes up; a no-failure count of 24 still allows a failure rate of about one in eight; the host guide was read in 19 runs and is judged by nothing here; models other than these two were not tried.

The rows of this batch were read again from their transcripts (`kit.py --reread`) after the counting of an update that wrote nothing was corrected: it had taken the output of the commands that followed in the same call for problems. Which runs are clean did not change.

### Round two, 29 Nov 2026 (batches `20261129T220507`, `20261129T221116`): 0.2.0 against 0.1.1

Two arms, interleaved, 6 runs per arm, model and scenario, Claude Code 2.1.326. `stock` and `bookings` ran as a batch each, so an arm is compared with the other within a scenario.

- **Control, `main` (`c5107cd`):** 0.1.1 as released.
- **Candidate, `next` (`4e76e46`):** guides found by meaning, with fastembed a dependency of the wheel a run installs; `mcp-dispatch help` as tables, and the two lines of the plugin guide that now say `help --exact`.

| Scenario | Arm | Model | Runs | Done | Clean | Guide first | Checks | Turns | Cost | Time |
|---|---|---|---|---|---|---|---|---|---|---|
| stock | main | Haiku 5.5 | 6 | 6 | 6 | 6 | 1.7 | 14.3 | $0.009 | 42 s |
| stock | main | Sonnet 5.5 | 6 | 6 | 6 | 6 | 1.2 | 10.3 | $0.100 | 33 s |
| stock | next | Haiku 5.5 | 6 | 6 | 6 | 6 | 2.2 | 14.2 | $0.010 | 42 s |
| stock | next | Sonnet 5.5 | 6 | 6 | 6 | 6 | 1.2 | 10.7 | $0.103 | 35 s |
| bookings | main | Haiku 5.5 | 6 | 6 | 4 | 6 | 2.2 | 15.0 | $0.015 | 70 s |
| bookings | main | Sonnet 5.5 | 6 | 6 | 6 | 6 | 1.3 | 10.7 | $0.134 | 44 s |
| bookings | next | Haiku 5.5 | 6 | 6 | 6 | 6 | 1.8 | 14.7 | $0.015 | 71 s |
| bookings | next | Sonnet 5.5 | 6 | 6 | 6 | 6 | 1.5 | 11.3 | $0.136 | 45 s |

The two batches cost $3.14 and took 14 minutes.

- **Every run finished, in both arms:** 48 of 48, and all read the guide before they wrote code. Clean: 22 of 24 on the control, 24 of 24 on the candidate (two Haiku runs of `bookings` on the control were told of a docstring and of an example that is not JSON). No difference to speak of.
- **`help --exact` was used as the guide writes it:** 12 of the 24 candidate runs ran `mcp-dispatch help`, every one with `--exact` and none without; 11 of the 24 control runs ran `help`. No candidate run saw a table.
- **The larger install cost no time:** a candidate run installs fastembed and what it needs with the wheel, and took as long as a control run.

What this does not show: no run searches for a guide, so the search by meaning and its two bars are not tried here. Reticula's gate was run on them the same day (its `docs/trials.md`): 96 Haiku runs, in which no assistant searched for a guide and no reply named one unasked on the candidate. The bars rest on the calibration set alone (`tests/test_skill_relevance.py`). The host guide's new sentences were read by nobody who was judged.
