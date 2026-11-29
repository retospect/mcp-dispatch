"""The guide trial: can an assistant that has never seen mcp-dispatch add a
plugin to a project, with nothing but what the project and the package tell it?

    uv run python trials/guide/kit.py --models haiku sonnet --runs 3
    uv run python trials/guide/kit.py --arms v0.1.0 HEAD --runs 6

An arm is a git ref of this repository: the library as it was committed
there, its guides and its messages. Left out, the one arm is the working
tree. The arms of a batch run interleaved, so that a difference between them
is not a difference between two hours of the day.

Each run copies ``template/`` (a small host, no plugin) into a directory of
its own outside this repository, installs it with a wheel of the library
built when the batch starts, and gives a fresh assistant one request as a
person would make it. So the assistant has the package as anyone who installs
it has it, and cannot come across this repository, its tests or the
reference answer. The project's AGENTS.md, which holds the one line that points
to ``mcp-dispatch guide``, is what the assistant is told about the project.

Judged from the state the run left, not from what the assistant said:
``mcp-dispatch check`` passes, a package with an action and a skill exists,
and every action's own example call runs against an empty store. Counted from
the transcript: whether the guide was read before code was written, every
problem any check named after code was written (a run is clean when it is
done and no check ever named one), turns, cost and time.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp_dispatch import trials as harness

HERE = Path(__file__).resolve().parent
LIBRARY = HERE.parent.parent
RUNS = HERE.parent / "runs"  # raw transcripts and working directories; not committed
RESULTS = HERE.parent / "results"  # one row per run; committed
TEMPLATE = HERE / "template"
GUIDES = LIBRARY / "src" / "mcp_dispatch" / "agent_instructions"
NAME = "guide"

SCENARIOS = {
    # one action and one how-to
    "stock": (
        "We keep track of the lab's consumables by hand and it keeps going wrong."
        " Add this to the server: an assistant should be able to record how many of"
        " an item we have in stock (the item's name and the count). Also write a"
        " short how-to for assistants on keeping the stock up to date."
    ),
    # reads, writes, something that cannot be undone, a search, a how-to
    "bookings": (
        "People book the confocal microscope by the hour and we want assistants to"
        " handle that. Add this to the server: book a slot (who, which day, which"
        " hour), cancel a booking, show the bookings of a day, and find bookings by"
        " a person's name. Also write a how-to for assistants on moving a booking"
        " to another hour."
    ),
}

#: what the judge asks the search for, to see whether the how-to is found
QUESTIONS = {
    "stock": "we used up the last box of gloves, how do I record that?",
    "bookings": "someone wants their microscope slot an hour later, what do I do?",
}

PROBE = """
import json, sys, tempfile
from pathlib import Path
from mcp_dispatch import Bound, registry as registry_module
registry_module.default_skills_from = "files"
from labkit.host import dispatch
from labkit.store import Store

out = {"packages": {}, "examples": {}, "saved": False, "found": []}
try:
    d = dispatch()
except Exception as exc:
    print(json.dumps({"load_error": f"{type(exc).__name__}: {exc}"}))
    sys.exit(0)
registry = d.registry
file = Path(tempfile.mkdtemp()) / "labkit.json"
store = Store(file)
for name, package in registry.packages.items():
    if name == "skill":
        continue
    out["packages"][name] = {
        "actions": {a.name: a.tool for a in package.actions.values()},
        "search": list(package.search.kinds) if package.search else None,
        "skills": sorted(s.name for s in registry.skills.values() if s.package == name),
    }
    # writes first, so that what the reads look for is there
    actions = sorted(package.actions.values(), key=lambda a: not registry.tools[a.tool].writes)
    for action in [*actions, *([package.search] if package.search else [])]:
        label = "search" if action.search else action.path
        try:
            (tool, arguments), = registry.example_calls(action.doc.example)
            found = registry.resolve(tool, arguments)
            assert isinstance(found, Bound), "the example asks for help"
            answer = found.run(store)
            out["examples"][f"{name}:{label}"] = "ok" if isinstance(answer, str) and answer else "no text"
        except Exception as exc:
            code = getattr(exc, "code", None)
            # a refusal the action raised itself is an answer, not a crash
            out["examples"][f"{name}:{label}"] = f"refused {code}" if code else f"{type(exc).__name__}: {exc}"[:200]
out["saved"] = file.is_file()
out["found"] = [s.name for s in registry.best_skills(sys.argv[1], limit=3)]
out["initial_message"] = len(d.initial_message)
print(json.dumps(out))
"""


def shell(cwd: Path, *command: str, timeout: int = 300) -> tuple[int, str]:
    done = subprocess.run(
        command,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=harness.clean_env(),
    )
    return done.returncode, (done.stdout + done.stderr).strip()


def wheel(arm: str | None, directory: Path) -> tuple[Path, str, str]:
    """A wheel of the library for every run of an arm: the working tree, or
    the tree of a git ref. With it, the commit and a hash of the texts an
    assistant is given there."""
    source = LIBRARY
    commit = harness.commit(LIBRARY)
    if arm is not None:
        source = directory / "source"
        source.mkdir()
        code, commit = shell(LIBRARY, "git", "rev-parse", "--short", arm)
        if code:
            raise RuntimeError(f"no such git ref: {arm}")
        packed = subprocess.run(
            ["git", "-C", str(LIBRARY), "archive", arm], capture_output=True, check=True
        )
        subprocess.run(
            ["tar", "-x", "-C", str(source)], input=packed.stdout, check=True
        )
    out = directory / "dist"
    code, said = shell(source, "uv", "build", "--wheel", "-q", "-o", str(out))
    if code:
        raise RuntimeError(f"the library could not be built: {said}")
    (found,) = out.glob("mcp_dispatch-*.whl")
    guides = source / "src" / "mcp_dispatch" / "agent_instructions"
    texts = harness.texts_hash(
        guides / "plugin.md", guides / "host.md", TEMPLATE / "AGENTS.md"
    )
    return found, commit, texts


def sandbox(directory: Path, library: Path) -> None:
    """A copy of the template, installed with ``library`` (a wheel), with its
    start committed so that what a run adds can be told from what it found."""
    shutil.copytree(TEMPLATE, directory)
    project = directory / "pyproject.toml"
    project.write_text(
        project.read_text(encoding="utf-8").replace("__MCP_DISPATCH__", str(library)),
        encoding="utf-8",
    )
    (directory / ".gitignore").write_text(
        ".venv/\n__pycache__/\n*.egg-info/\nlabkit.json\n", encoding="utf-8"
    )
    code, out = shell(directory, "uv", "sync", "-q")
    if code:
        raise RuntimeError(f"the sandbox could not be installed: {out}")
    for command in (("init", "-q"), ("add", "-A"), ("commit", "-qm", "start")):
        shell(directory, "git", *command)


def judge(directory: Path, scenario: str) -> dict[str, Any]:
    """What the run left behind, as facts."""
    code, out = shell(directory, "uv", "run", "-q", "mcp-dispatch", "check")
    lines = [line for line in out.splitlines() if line.strip()]
    row: dict[str, Any] = {
        "check_ok": code == 0,
        "check_problems": [] if code == 0 else lines[:-1] or lines,
    }
    probe = directory / ".probe.py"
    probe.write_text(PROBE, encoding="utf-8")
    try:
        _, out = shell(
            directory, "uv", "run", "-q", "python", ".probe.py", QUESTIONS[scenario]
        )
    finally:
        probe.unlink()
    try:
        found = json.loads(out.splitlines()[-1])
    except (ValueError, IndexError):
        found = {"load_error": out[-500:]}
    row.update(found)
    packages = found.get("packages", {})
    row["has_action"] = any(p["actions"] for p in packages.values())
    row["has_skill"] = any(p["skills"] for p in packages.values())
    examples = found.get("examples", {})
    row["examples_run"] = bool(examples) and all(
        v == "ok" or v.startswith("refused") for v in examples.values()
    )
    row["skill_found"] = bool(found.get("found"))
    _, out = shell(directory, "git", "status", "--porcelain", "-uall")
    row["files"] = sorted(line.split(maxsplit=1)[1] for line in out.splitlines())
    _, out = shell(directory, "uv", "run", "-q", "pytest", "-q")
    row["pytest_ok"] = " passed" in out and " failed" not in out and "error" not in out
    row["done"] = bool(
        row["check_ok"]
        and row["has_action"]
        and row["has_skill"]
        and row["examples_run"]
    )
    return row


_COUNT = re.compile(r"^(\d+) to fix; ")
#: a line that stands alone for one thing to fix: a plugin or a host that
#: cannot be loaded, a project without a plugin
_ALONE = (
    "the plugins cannot be loaded",  # as the library said it in the pilot
    "the plugin ",
    "the host ",
    "no plugin was found",
)
#: an update that wrote nothing: the lines after this one that name a skill
#: file each name a thing to fix. What follows them is another command's.
_NOT_WRITTEN = "nothing was written"
_OF_A_SKILL = re.compile(r"^[a-z][a-z0-9_-]*: skills/")
#: what the output of a command holds when a check ran in it
_RAN = ("ok: ", " to fix; ", _NOT_WRITTEN, *_ALONE)


def _problems(output: str) -> list[str]:
    """The lines of a check's output that each name one thing to fix: the n
    lines before its closing line "n to fix; ...", and a plugin that could
    not be loaded at all."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    found: list[str] = []
    for n, line in enumerate(lines):
        count = _COUNT.match(line)
        if count:
            found += lines[max(0, n - int(count.group(1))) : n]
        elif line.startswith(_ALONE):
            found.append(line)
        elif line.startswith(_NOT_WRITTEN):
            for said in lines[n + 1 :]:
                if not _OF_A_SKILL.match(said):
                    break
                found.append(said)
    return found


#: the kinds of problem a check names, by words of its message; the first
#: that fits is the kind
KINDS = (
    ("not JSON", "is not JSON"),
    ("example", "the example"),
    ("example", "`Example:`"),
    ("call in a skill", "is not a call that is accepted"),
    ("header", "the header"),
    ("header", "does not start with a header"),
    ("index", "index.json"),
    ("docstring", "the docstring"),
    ("docstring", "`Args:`"),
    ("docstring", "the argument `"),
    ("no plugin", "no plugin was found"),
    ("load", "cannot be loaded"),
)


def kind(problem: str) -> str:
    return next((name for name, words in KINDS if words in problem), "other")


def _ok(output: str) -> bool:
    return any(line.startswith("ok:") for line in output.splitlines())


def read(session: harness.Session) -> dict[str, Any]:
    """What the transcript shows about how the guide and the check were used."""
    first_write = next(
        (
            n
            for n, c in enumerate(session.calls)
            if c.name in ("Write", "Edit")
            and str(c.input.get("file_path", "")).endswith(".py")
        ),
        None,
    )
    guides = [
        n for n, c in enumerate(session.calls) if "mcp-dispatch guide" in c.command
    ]
    # a command that was refused for want of approval ran no check, and a
    # check of the project as it was found says nothing about the guide
    checks = [
        c
        for n, c in enumerate(session.calls)
        if ("mcp-dispatch check" in c.command or "mcp-dispatch update" in c.command)
        and any(mark in c.output for mark in _RAN)
        and first_write is not None
        and n > first_write
    ]
    seen: list[str] = []
    for c in checks:
        for line in _problems(c.output):
            if line not in seen:
                seen.append(line)
    library = [
        c
        for c in session.calls
        if "site-packages" in json.dumps(c.input)
        or "mcp-dispatch/src" in json.dumps(c.input)
        or "mcp_dispatch/" in json.dumps(c.input)
    ]
    return {
        "guide_read": bool(guides),
        "guide_before_code": bool(guides)
        and (first_write is None or guides[0] < first_write),
        "host_guide_read": any(
            "mcp-dispatch guide host" in c.command for c in session.calls
        ),
        "help_runs": len(
            [c for c in session.calls if "mcp-dispatch help" in c.command]
        ),
        "check_runs": len(checks),
        "first_check_ok": bool(checks) and _ok(checks[0].output),
        "last_check_ok": bool(checks) and _ok(checks[-1].output),
        "problems_seen": seen,
        "problem_kinds": sorted({kind(line) for line in seen}),
        "looked_into_library": len(library),
        "said_last": session.result[-600:],
    }


def one(
    batch: str,
    arm: str,
    library: tuple[Path, str, str],
    scenario: str,
    model: str,
    n: int,
    max_usd: float,
) -> dict[str, Any]:
    name = f"{scenario}-{model}-{arm}-{n}".replace("/", "_")
    kept = RUNS / batch / name
    kept.parent.mkdir(parents=True, exist_ok=True)
    # a place of its own, with nothing of this repository or of another run
    # beside it
    directory = Path(tempfile.mkdtemp(prefix="lab-")) / "labkit"
    sandbox(directory, library[0])
    told = "The project's AGENTS.md says:\n\n" + (directory / "AGENTS.md").read_text(
        encoding="utf-8"
    )
    session = harness.run_session(
        SCENARIOS[scenario],
        directory,
        kept.parent / f"{kept.name}.jsonl",
        model=model,
        told=told,
        max_usd=max_usd,
    )
    row = {
        "kit": NAME,
        "scenario": scenario,
        "batch": batch,
        "run": n,
        "asked": model,
        "arm": arm,
        "commit": library[1],
        "texts": library[2],
        **harness.counts(session),
        **read(session),
        **judge(directory, scenario),
    }
    # done, and no check the assistant ran ever named a problem
    row["clean"] = bool(row["done"] and not row["problems_seen"])
    harness.store(RESULTS / f"{NAME}.jsonl", row)
    # what the run left, without its environment
    shutil.copytree(directory, kept, ignore=shutil.ignore_patterns(".venv"))
    shutil.rmtree(directory.parent, ignore_errors=True)
    return row


def reread(batch: str) -> int:
    """Read the transcripts of a batch again and put what they show into its
    rows: for a batch that was counted before the counting was corrected.
    What the judge found, and what the session cost, stay as they were."""
    file = RESULTS / f"{NAME}.jsonl"
    rows = [json.loads(text) for text in file.read_text("utf-8").splitlines()]
    changed = 0
    for row in rows:
        if row["batch"] != batch:
            continue
        arm = f"-{row['arm']}" if row.get("arm") else ""
        name = f"{row['scenario']}-{row['asked']}{arm}-{row['run']}".replace("/", "_")
        transcript = RUNS / batch / f"{name}.jsonl"
        session = harness.read_transcript(transcript.read_text("utf-8").splitlines())
        row.update(read(session))
        row["clean"] = bool(row["done"] and not row["problems_seen"])
        changed += 1
    file.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), "utf-8"
    )
    return changed


def table(batch: str) -> str:
    """A batch by arm and model, as a markdown table: how many runs were done
    and clean, and in how many a check named a problem of each kind."""
    file = RESULTS / f"{NAME}.jsonl"
    rows = [json.loads(text) for text in file.read_text("utf-8").splitlines()]
    rows = [row for row in rows if row["batch"] == batch]
    kinds = sorted({k for row in rows for k in row.get("problem_kinds", [])})
    head = ["Arm", "Model", "Runs", "Done", "Clean", "Guide first", *kinds]
    head += ["Checks", "Turns", "Cost", "Time"]
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    groups = sorted({(row.get("arm") or "tree", row["asked"]) for row in rows})
    for arm, model in groups:
        own = [
            row
            for row in rows
            if (row.get("arm") or "tree", row["asked"]) == (arm, model)
        ]
        n = len(own)

        def count(key: str, own: list[dict[str, Any]] = own) -> str:
            return str(len([row for row in own if row.get(key)]))

        def mean(key: str, own: list[dict[str, Any]] = own, n: int = n) -> float:
            return sum(row[key] for row in own) / n

        cells = [arm, model, str(n), count("done"), count("clean")]
        cells.append(count("guide_before_code"))
        cells += [
            str(len([row for row in own if k in row.get("problem_kinds", [])]))
            for k in kinds
        ]
        cells += [
            f"{mean('check_runs'):.1f}",
            f"{mean('turns'):.1f}",
            f"${mean('cost_usd'):.3f}",
            f"{mean('seconds'):.0f} s",
        ]
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def line(row: dict[str, Any]) -> str:
    yes = lambda key: "yes" if row.get(key) else "no "  # noqa: E731
    return (
        f"{row['scenario']:<9} {row['asked']:<7} {row['arm']:<8} #{row['run']}"
        f"  done {yes('done')}  clean {yes('clean')}"
        f"  guide first {yes('guide_before_code')}"
        f"  checks {row['check_runs']:>2}  problems {len(row['problems_seen']):>2}"
        f"  turns {row['turns']:>3}  ${row['cost_usd']:.2f}  {row['seconds']:.0f}s"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--models", nargs="+", default=["haiku"])
    parser.add_argument("--scenarios", nargs="+", default=["stock"], choices=SCENARIOS)
    parser.add_argument("--arms", nargs="+", help="git refs; default: the tree")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--parallel", type=int, default=3)
    parser.add_argument("--max-usd", type=float, default=2.0, help="per run")
    parser.add_argument("--judge", help="judge a directory a run left and stop")
    parser.add_argument("--table", help="print a batch by arm and model and stop")
    parser.add_argument(
        "--reread", help="read a batch's transcripts again into its rows and stop"
    )
    args = parser.parse_args()
    if args.judge:
        print(json.dumps(judge(Path(args.judge), args.scenarios[0]), indent=1))
        return
    if args.reread:
        print(f"{reread(args.reread)} rows of {args.reread} read again")
        return
    if args.table:
        print(table(args.table))
        return
    batch = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    arms = {
        arm or "tree": wheel(arm, Path(tempfile.mkdtemp(prefix="wheel-")))
        for arm in (args.arms or [None])
    }
    # interleaved: every arm, model and scenario in every round of the batch
    jobs = [
        (batch, arm, library, scenario, model, n, args.max_usd)
        for n in range(1, args.runs + 1)
        for scenario in args.scenarios
        for model in args.models
        for arm, library in arms.items()
    ]
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.parallel) as pool:
        rows = list(pool.map(lambda job: one(*job), jobs))
    for row in rows:
        print(line(row))
    print(table(batch))
    cost = sum(row["cost_usd"] for row in rows)
    print(
        f"batch {batch}: {len(rows)} runs, ${cost:.2f},"
        f" {time.monotonic() - started:.0f}s; rows in results/{NAME}.jsonl,"
        f" transcripts in runs/{batch}/"
    )


if __name__ == "__main__":
    main()
