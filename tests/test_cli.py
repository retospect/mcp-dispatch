"""The command line, called inside the process: the guides, the check, the
updater, the help an assistant would read."""

from __future__ import annotations

import importlib
import shlex
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import (
    GET,
    GROUP,
    Dispatch,
    Plugin,
    PluginError,
    Registry,
    action,
    cli,
)
from mcp_dispatch import registry as registry_module
from tests.helpers import Point, copy_reference

OK = "ok: 1 package, 3 published methods, 1 skill. Read before the first call: "
TO_FIX = " to fix; `mcp-dispatch guide` says how each is meant"
NOTHING = (
    "no plugin was found, so nothing was checked. List the plugin class in"
    ' pyproject.toml under [project.entry-points."{group}"] and install the project'
    " again (`uv run` does that by itself)"
)
NAME = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md; rename the file"
)
FORM = 'host is "<module>:<name>", e.g. "my_package.host:dispatch"; got '
HOST = '''\
"""The lab's host, as its project names it for the command line."""

from mcp_dispatch import Dispatch

from stock import Stock

dispatch = Dispatch()
dispatch.add("stock", Stock)
dispatch.add_initial_message("You keep the stock of the lab.")


def make() -> Dispatch:
    made = Dispatch()
    made.add("stock", Stock)
    return made


def closed() -> Dispatch:
    raise RuntimeError("the store is closed")


def found() -> Dispatch:
    made = Dispatch()
    made.find_plugins()
    return made


def bare() -> Dispatch:
    return Dispatch(group="lab.plugins")


def typo() -> Dispatch:
    made = Dispatch()
    made.registr.register("stock", Stock)
    return made


number = 5


def count() -> int:
    return number
'''


class Rough(Plugin):
    @action(GET)
    def go(self, call: Any, *, thing: str) -> str:
        """Look at a thing.

        Args:
            thing: What to look at, e.g. "coin".

        Example:
            get {"path": "rough/go", "thing": "coin"}
        """
        return thing


ROUGH = [
    "rough: the plugin class needs a docstring whose first line says what the"
    " package is for",
    "rough/go: the docstring needs `Returns:`, what comes back",
]


@pytest.fixture(autouse=True)
def directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Every command runs in a directory of its own, without a pyproject."""
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def installed(monkeypatch: pytest.MonkeyPatch) -> Callable[..., list[str]]:
    """Installs plugins by name, whatever the group; returns the groups that
    were looked in."""
    asked: list[str] = []

    def install(**plugins: Any) -> list[str]:
        points = [Point(name, loaded) for name, loaded in plugins.items()]

        def entry_points(group: str) -> list[Point]:
            asked.append(group)
            return points

        monkeypatch.setattr(registry_module, "entry_points", entry_points)
        return asked

    install()
    return install


@pytest.fixture
def project(
    directory: Path, monkeypatch: pytest.MonkeyPatch, installed: Any
) -> Iterator[Path]:
    """A project that is a host of its own: `labhost` with the reference
    plugin beside it, both to be imported."""
    copy_reference(directory)
    (directory / "labhost.py").write_text(HOST, encoding="utf-8")
    monkeypatch.syspath_prepend(directory)
    yield directory
    for name in ("labhost", "stock"):
        sys.modules.pop(name, None)


def lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """What a command printed, and nothing on the error stream."""
    out, err = capsys.readouterr()
    assert err == ""
    return out.splitlines()


# --- the guides -----------------------------------------------------------------


def test_guide_prints_the_guide_for_the_author_of_a_plugin(capsys):
    assert cli.main(["guide"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[0] == "# Write a plugin for mcp-dispatch"
    assert out == cli.guide() + "\n" == cli.guide("plugin") + "\n" and err == ""
    assert cli.main(["guide", "plugin"]) == 0
    assert capsys.readouterr().out == out


def test_guide_host_prints_the_guide_for_a_host(capsys):
    assert cli.main(["guide", "host"]) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[0] == "# Set up a host for mcp-dispatch"
    assert out == cli.guide("host") + "\n" and err == ""


def test_each_guide_ships_in_the_package_and_names_the_other():
    assert cli.GUIDES == ("plugin", "host")
    for name in cli.GUIDES:
        assert cli.guide(name).startswith("# ") and len(cli.guide(name)) > 2000
    assert "`uv run mcp-dispatch guide host`" in cli.guide("plugin")
    assert "(`mcp-dispatch guide`)" in cli.guide("host")


def test_a_guide_that_is_not_there_and_a_command_that_is_not_one_are_refused(capsys):
    for arguments in (["guide", "server"], ["serve"], []):
        with pytest.raises(SystemExit) as caught:
            cli.main(arguments)
        assert caught.value.code == 2
        assert capsys.readouterr().err.startswith("usage: mcp-dispatch ")


def test_the_module_runs_as_the_command():
    done = subprocess.run(
        [sys.executable, "-m", "mcp_dispatch", "guide", "host"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout == cli.guide("host") + "\n"


# --- the settings ---------------------------------------------------------------


def test_the_settings_are_the_table_of_the_pyproject_in_the_directory(directory):
    assert cli.settings() == cli.settings(directory) == {}
    pyproject = directory / "pyproject.toml"
    pyproject.write_text('[project]\nname = "labkit"\n', encoding="utf-8")
    assert cli.settings() == {}
    pyproject.write_text(
        '[project]\nname = "labkit"\n\n'
        '[tool.mcp-dispatch]\nhost = "labkit.host:dispatch"\n'
        'contract = "tests/contract.json"\n\n'
        "[tool.ruff]\nline-length = 88\n",
        encoding="utf-8",
    )
    table = {"host": "labkit.host:dispatch", "contract": "tests/contract.json"}
    assert cli.settings() == cli.settings(directory) == table
    # of this directory, not of one above it
    (directory / "src").mkdir()
    assert cli.settings(directory / "src") == {}


def test_the_table_the_command_line_shows_is_the_settings_it_reads(directory):
    shown = cli.__doc__.partition("[tool.mcp-dispatch]\n")[2].partition("\n\n")[0]
    lines = [line.strip() for line in shown.splitlines() if line.strip()]
    assert [line.partition(" = ")[0] for line in lines] == [
        "host",
        "contract",
        "group",
        "call",
    ]
    (directory / "pyproject.toml").write_text(
        "[tool.mcp-dispatch]\n" + "\n".join(lines) + "\n", encoding="utf-8"
    )
    assert cli.settings() == {
        "host": "my_package.host:dispatch",
        "contract": "tests/contract.json",
        "group": "my_host.plugins",
        "call": "my_package.host:store",
    }


# --- check ----------------------------------------------------------------------


def test_check_prints_ok_and_returns_0_when_nothing_is_wrong(stock, installed, capsys):
    asked = installed(stock=stock)
    assert cli.main(["check"]) == 0
    (said,) = lines(capsys)
    assert said.startswith(OK) and said.endswith(").")
    assert "(the initial message 0, 5 tools " in said
    assert asked == ["mcp_dispatch.plugins"]


def test_check_prints_each_problem_and_how_many_and_returns_1(stock, installed, capsys):
    installed(stock=stock, rough=Rough)
    assert cli.main(["check"]) == 1
    assert lines(capsys) == [*ROUGH, f"2{TO_FIX}"]


def test_check_looks_in_the_group_it_is_given(stock, installed, directory, capsys):
    asked = installed(stock=stock)
    assert cli.main(["check", "--group", "lab.plugins"]) == 0
    assert cli.main(["check"]) == 0
    assert asked == ["lab.plugins", "mcp_dispatch.plugins"]
    first, second = lines(capsys)
    assert first == second and first.startswith(OK)
    # the project's settings name it once and for all; the flag goes before them
    (directory / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\ngroup = "bench.plugins"\n', encoding="utf-8"
    )
    assert cli.main(["check"]) == 0
    assert cli.main(["check", "--group", "lab.plugins"]) == 0
    assert asked[2:] == ["bench.plugins", "lab.plugins"]


def test_check_and_update_say_that_no_plugin_was_found_and_return_1(installed, capsys):
    asked = installed()
    for command in ("check", "update"):
        # never `ok`: a plugin whose entry point is missing is not one in order
        assert cli.main([command]) == 1
        assert lines(capsys) == [NOTHING.format(group="mcp_dispatch.plugins")]
        assert cli.main([command, "--group", "lab.plugins"]) == 1
        assert lines(capsys) == [NOTHING.format(group="lab.plugins")]
    assert asked == ["mcp_dispatch.plugins", "lab.plugins"] * 2
    # the help is there to be read all the same
    assert cli.main(["help"]) == 0
    assert lines(capsys)[0] == "No package is installed here."
    # and names no package where there is none to name
    assert cli.main(["help", "shelf/"]) == 1
    assert capsys.readouterr() == (
        "",
        "[error:NotFound] no package 'shelf' is installed here\n",
    )


def test_the_group_of_a_project_is_named_in_its_pyproject(
    stock, installed, directory, capsys
):
    asked = installed(stock=stock)
    (directory / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\ngroup = "bench.plugins"\n', encoding="utf-8"
    )
    assert cli.settings() == {"group": "bench.plugins"}
    for arguments in (["check"], ["update"], ["help", "stock/"]):
        assert cli.main(arguments) == 0
    assert asked == ["bench.plugins"] * 3
    capsys.readouterr()
    # the flag goes before the settings
    assert cli.main(["check", "--group", "lab.plugins"]) == 0
    assert asked[3:] == ["lab.plugins"]
    capsys.readouterr()
    # where nothing is found, the group to list the plugin under is that one
    installed()
    for command in ("check", "update"):
        assert cli.main([command]) == 1
        assert lines(capsys) == [NOTHING.format(group="bench.plugins")]


def test_a_host_of_the_project_goes_before_the_group_its_pyproject_names(
    project, installed, capsys
):
    asked = installed(rough=Rough)
    (project / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "labhost:make"\ngroup = "bench.plugins"\n',
        encoding="utf-8",
    )
    # the host says which plugins it has: no group is looked in
    assert cli.main(["check"]) == 0
    assert lines(capsys)[0].startswith(OK)
    assert asked == []


def test_where_no_plugin_is_found_nothing_is_compared_and_nothing_is_written(
    stock, installed, directory, capsys
):
    installed(stock=stock)
    assert cli.main(["update", "--contract", "pinned.json"]) == 0
    capsys.readouterr()
    pinned = directory / "pinned.json"
    before = pinned.read_text(encoding="utf-8")
    assert '"stock/show"' in before
    # the entry point is gone: the contract is not said to differ, which would
    # hide what is wrong, and the update does not empty it
    installed()
    said = [NOTHING.format(group="mcp_dispatch.plugins")]
    for command in ("check", "update"):
        assert cli.main([command, "--contract", "pinned.json"]) == 1
        assert lines(capsys) == said
        assert pinned.read_text(encoding="utf-8") == before
    # nor is a contract written that was not there, or said to be missing
    for command in ("check", "update"):
        assert cli.main([command, "--contract", "other.json"]) == 1
        assert lines(capsys) == said
    assert not (directory / "other.json").exists()
    # the same where the project's settings name the contract
    (directory / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\ncontract = "pinned.json"\n', encoding="utf-8"
    )
    for command in ("check", "update"):
        assert cli.main([command]) == 1
        assert lines(capsys) == said
        assert pinned.read_text(encoding="utf-8") == before
    # with the plugin found again, the contract is the one that was pinned
    installed(stock=stock)
    assert cli.main(["check"]) == 0
    assert lines(capsys)[0].startswith(OK)


def test_check_reads_the_skill_files_and_finds_an_index_that_is_stale(
    stock, installed, directory, capsys
):
    installed(stock=stock)
    skills = directory / "reference" / "skills"
    text = (skills / "keep-stock.md").read_text(encoding="utf-8")
    (skills / "count-stock.md").write_text(text, encoding="utf-8")
    # a running host refuses this plugin; the check says what to run
    assert cli.main(["check"]) == 1
    assert lines(capsys) == [
        "stock: skills/index.json is out of date; run `mcp-dispatch update`",
        f"1{TO_FIX}",
    ]
    (skills / "index.json").unlink()
    assert cli.main(["check"]) == 1
    assert lines(capsys) == [
        "stock: skills/index.json is missing; run `mcp-dispatch update`",
        f"1{TO_FIX}",
    ]


def test_check_compares_the_contract_it_is_given(stock, installed, directory, capsys):
    installed(stock=stock)
    assert cli.main(["check", "--contract", "pinned/contract.json"]) == 1
    assert lines(capsys) == [
        "the pinned contract pinned/contract.json is missing; run"
        " `mcp-dispatch update --contract pinned/contract.json`",
        f"1{TO_FIX}",
    ]
    assert cli.main(["update", "--contract", "pinned/contract.json"]) == 0
    assert lines(capsys)[:2] == [
        f"unchanged {directory / 'reference' / 'skills' / 'index.json'}",
        "wrote pinned/contract.json",
    ]
    assert (directory / "pinned" / "contract.json").is_file()
    assert cli.main(["check", "--contract", "pinned/contract.json"]) == 0
    assert lines(capsys)[0].startswith(OK)
    # the project's settings name it once and for all
    (directory / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\ncontract = "pinned/contract.json"\n', encoding="utf-8"
    )
    assert cli.main(["check"]) == 0
    capsys.readouterr()
    installed(stock=stock, rough=Rough)
    assert cli.main(["check"]) == 1
    assert lines(capsys) == [
        *ROUGH,
        "the paths or their arguments differ from the pinned contract"
        " pinned/contract.json. If the change is meant, run `mcp-dispatch update"
        " --contract pinned/contract.json`; callers will have to follow it",
        f"3{TO_FIX}",
    ]
    # the flag goes before the settings
    assert cli.main(["check", "--contract", "other.json"]) == 1
    assert "the pinned contract other.json is missing" in lines(capsys)[2]


def test_the_command_for_a_contract_is_one_a_shell_takes(
    stock, installed, directory, capsys
):
    installed(stock=stock)
    (directory / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\ncontract = "my tests/contract.json"\n', encoding="utf-8"
    )
    assert cli.main(["check"]) == 1
    (missing, _) = lines(capsys)
    assert missing == (
        "the pinned contract my tests/contract.json is missing; run `mcp-dispatch"
        " update --contract 'my tests/contract.json'`"
    )
    # as a shell splits it, the command is the one that writes this file
    command = shlex.split(missing.split("`")[1])
    assert command == ["mcp-dispatch", "update", "--contract", "my tests/contract.json"]
    assert cli.main(command[1:]) == 0
    assert lines(capsys)[1] == "wrote my tests/contract.json"
    assert (directory / "my tests" / "contract.json").is_file()
    assert cli.main(["check"]) == 0
    capsys.readouterr()
    installed(stock=stock, rough=Rough)
    assert cli.main(["check"]) == 1
    assert lines(capsys)[2] == (
        "the paths or their arguments differ from the pinned contract my"
        " tests/contract.json. If the change is meant, run `mcp-dispatch update"
        " --contract 'my tests/contract.json'`; callers will have to follow it"
    )


def test_a_plugin_that_cannot_be_loaded_makes_every_command_return_1(installed, capsys):
    installed(stock=ImportError("No module named 'stock'"))
    for command in ("check", "update", "help"):
        assert cli.main([command]) == 1
        out, err = capsys.readouterr()
        assert out == ""
        # the error's own message, and no traceback
        assert err == (
            "the plugin 'stock' (stock:Plugin) cannot be loaded: No module named"
            " 'stock'\n"
        )


def test_the_check_runs_where_the_mcp_extra_is_not_installed(project):
    code = (
        "import sys\n"
        "sys.modules['mcp'] = None  # as where only mcp-dispatch is installed\n"
        "from mcp_dispatch import cli\n"
        "raise SystemExit(cli.main(['check', '--host', 'labhost:make']))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code],
        cwd=project,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    assert done.stdout.startswith(OK)


def test_a_command_leaves_the_process_reading_skills_from_where_it_read_them(
    stock, installed, directory, capsys
):
    installed(stock=stock)
    for command in (["check"], ["update"], ["help"], ["check", "--host", "nobody"]):
        before = registry_module.default_skills_from
        cli.main(command)
        assert registry_module.default_skills_from == before, command
        assert Registry().skills_from == before
    capsys.readouterr()
    # a host that is started in this process after a command reads the index, as
    # a running host does: it refuses a plugin whose index is missing
    (directory / "reference" / "skills" / "index.json").unlink()
    with pytest.raises(ValueError, match=r"index\.json is missing"):
        Dispatch().add("stock", stock)


def test_a_host_is_loaded_with_its_skills_read_from_their_files(
    stock, installed, monkeypatch
):
    installed(stock=stock)
    assert registry_module.default_skills_from == "index"
    dispatch = cli.load(None, GROUP)
    assert dispatch.registry.skills_from == "files"
    assert registry_module.default_skills_from == "index"
    # what it was is put back, whatever it was and however the loading ends
    installed(stock=ImportError("No module named 'stock'"))
    with pytest.raises(PluginError):
        cli.load(None, GROUP)
    with pytest.raises(cli.HostError):
        cli.load("nobody", GROUP)
    assert registry_module.default_skills_from == "index"
    monkeypatch.setattr(registry_module, "default_skills_from", "files")
    installed(stock=stock)
    assert cli.load(None, GROUP).registry.skills_from == "files"
    assert registry_module.default_skills_from == "files"


# --- update ---------------------------------------------------------------------


def test_update_writes_the_index_and_then_checks(stock, installed, directory, capsys):
    installed(stock=stock)
    index = directory / "reference" / "skills" / "index.json"
    before = index.read_text(encoding="utf-8")
    index.unlink()
    assert cli.main(["update"]) == 0
    wrote, said = lines(capsys)
    assert wrote == f"wrote {index}" and said.startswith(OK)
    assert index.read_text(encoding="utf-8") == before
    assert cli.main(["update"]) == 0
    assert lines(capsys) == [f"unchanged {index}", said]
    assert cli.main(["check"]) == 0
    assert lines(capsys) == [said]


def test_update_returns_1_when_what_it_cannot_write_right_is_left(
    stock, installed, directory, capsys
):
    installed(stock=stock, rough=Rough)
    index = directory / "reference" / "skills" / "index.json"
    index.unlink()
    assert cli.main(["update"]) == 1
    assert lines(capsys) == [f"wrote {index}", *ROUGH, f"2{TO_FIX}"]
    assert index.is_file()


def test_update_writes_nothing_when_a_skill_cannot_be_read(
    stock, installed, directory, capsys
):
    installed(stock=stock)
    skills = directory / "reference" / "skills"
    before = (skills / "index.json").read_text(encoding="utf-8")
    (skills / "torn.md").write_text("---\ntitle: Torn\n", encoding="utf-8")
    assert cli.main(["update", "--contract", "contract.json"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        "nothing was written:\n"
        "stock: skills/torn.md: the header is not closed (a second line `---`)\n"
    )
    assert (skills / "index.json").read_text(encoding="utf-8") == before
    assert not (directory / "contract.json").exists()
    # the check says the same, as a problem
    assert cli.main(["check"]) == 1
    assert lines(capsys) == [
        "stock: skills/torn.md: the header is not closed (a second line `---`)",
        f"1{TO_FIX}",
    ]


def test_a_skill_file_that_is_not_named_in_lower_case_fails_check_and_update(
    stock, installed, directory, capsys
):
    installed(stock=stock)
    skills = directory / "reference" / "skills"
    before = (skills / "index.json").read_text(encoding="utf-8")
    text = (skills / "keep-stock.md").read_text(encoding="utf-8")
    (skills / "keep-stock.md").unlink()
    (skills / "Keep-Stock.md").write_text(text, encoding="utf-8")
    assert cli.main(["check"]) == 1
    assert lines(capsys) == [f"stock: skills/Keep-Stock.md: {NAME}", f"1{TO_FIX}"]
    assert cli.main(["update"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == f"nothing was written:\nstock: skills/Keep-Stock.md: {NAME}\n"
    assert (skills / "index.json").read_text(encoding="utf-8") == before
    # the skill is left out: no help names it
    assert cli.main(["help", "stock/"]) == 0
    assert not [line for line in lines(capsys) if line.startswith("skills:")]


# --- help -----------------------------------------------------------------------


def test_help_prints_what_a_path_that_ends_in_a_question_mark_answers(
    stock, installed, capsys
):
    installed(stock=stock)
    assert cli.main(["help", "--exact"]) == 0
    root = lines(capsys)
    assert root[:4] == [
        "Packages installed here:",
        "- skill: How-to guides: which calls to make for a task, in which order,"
        " and why.",
        "- stock: Consumables in stock: how many of each item the lab has.",
        'Search: the `search` tool searches all of them, search {"q": "<words>"};'
        ' the path "search?" shows its arguments.',
    ]
    assert cli.main(["help", "--exact", "stock/"]) == 0
    package = lines(capsys)
    assert package == [
        "stock: Consumables in stock: how many of each item the lab has.",
        "through `get`:",
        "- stock/show: Show how many of an item the lab has.",
        "through `create`:",
        "- stock/set: Set how many of an item the lab has.",
        "found through the `search` tool: item",
        "skills: keep-stock",
        'next: "stock/<action>?" shows an action\'s arguments',
    ]
    assert cli.main(["help", "--exact", "stock/show"]) == 0
    one = lines(capsys)
    assert one == [
        "stock/show (tool: get): Show how many of an item the lab has.",
        "Arguments:",
        '- item (string; required): The item\'s name, e.g. "nitrile gloves M".',
        "Returns: The item with its count.",
        'Example: get {"path": "stock/show", "item": "nitrile gloves M"}',
        "Skills that use it: keep-stock",
    ]
    # the question mark may be written, as in a call
    for path, answer in (("?", root), ("stock/?", package), ("stock/show?", one)):
        assert cli.main(["help", "--exact", path]) == 0
        assert lines(capsys) == answer
    assert cli.main(["help", "--exact", "search"]) == 0
    assert lines(capsys)[1] == "Kinds: skill (skill); item (stock)"


@pytest.mark.parametrize(
    "path", ["", "stock/", "stock/set", "stock/show/item", "search"]
)
def test_exact_help_prints_the_registry_answer_byte_for_byte(
    path, stock, installed, capsys
):
    installed(stock=stock)
    registry = cli.load(None, GROUP).registry
    assert cli.main(["help", "--exact", path]) == 0
    assert capsys.readouterr() == (registry.help(path) + "\n", "")


def test_help_lists_exactly_the_packages_actions_kinds_and_arguments_in_compact_help(
    stock, installed, capsys, monkeypatch
):
    installed(stock=stock)
    monkeypatch.setenv("COLUMNS", "80")
    registry = cli.load(None, GROUP).registry

    def first_columns(path):
        assert cli.main(["help", path]) == 0
        return [
            left.strip()
            for left, delimiter, _ in (line.partition(" | ") for line in lines(capsys))
            if delimiter
        ]

    def bullets(text):
        return [
            line.split()[1].rstrip(":")
            for line in text.splitlines()
            if line.startswith("- ")
        ]

    assert first_columns("") == ["package", *bullets(registry.help(""))]
    assert first_columns("stock/") == ["action", *bullets(registry.help("stock/"))]
    assert first_columns("stock/set") == [
        "argument",
        *bullets(registry.help("stock/set")),
    ]
    search_rows = ["kind", "skill", "item"]
    for block in registry.help("search").split("Arguments:")[1:]:
        search_rows.extend(["argument", *bullets(block)])
    assert first_columns("search") == search_rows


def test_a_call_for_help_still_prints_the_compact_answer(stock, installed, capsys):
    installed(stock=stock)
    registry = cli.load(None, GROUP).registry
    assert cli.main(["call", "get", "stock/show?"]) == 0
    assert capsys.readouterr() == (registry.help("stock/show") + "\n", "")


@pytest.mark.parametrize("width", [60, 80, 120])
def test_help_aligns_columns_and_wraps_long_lines_but_keeps_examples_intact(
    width, stock, installed, capsys, monkeypatch
):
    installed(stock=stock)
    monkeypatch.setenv("COLUMNS", str(width))
    registry = cli.load(None, GROUP).registry
    for path in ("", "stock/", "stock/set", "stock/show/item", "search"):
        assert cli.main(["help", path]) == 0
        output = lines(capsys)
        examples = ("Example: ", "For several kinds send several calls: ")
        assert [line for line in output if line.startswith(examples)] == [
            line
            for line in registry.help(path).splitlines()
            if line.startswith(examples)
        ]
        assert all(
            len(line) <= width for line in output if not line.startswith(examples)
        )
        for index, line in enumerate(output):
            if "-+-" in line:
                separators = [pos for pos, char in enumerate(line) if char == "+"]
                assert [
                    pos for pos, char in enumerate(output[index - 1]) if char == "|"
                ] == separators
                for row in output[index + 1 :]:
                    if not row:
                        break
                    if " | " in row:
                        assert [
                            pos for pos, char in enumerate(row) if char == "|"
                        ] == separators
                    else:
                        assert len(row) - len(row.lstrip()) == separators[-1] + 2


def test_help_uses_the_same_layout_with_a_terminal_and_with_redirected_stdout(
    stock, installed, capsys, monkeypatch
):
    installed(stock=stock)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert cli.main(["help", "stock/set"]) == 0
    terminal = capsys.readouterr()
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert cli.main(["help", "stock/set"]) == 0
    assert capsys.readouterr() == terminal


def test_help_for_an_argument_prints_labelled_lines_without_a_table(
    stock, installed, capsys, monkeypatch
):
    installed(stock=stock)
    monkeypatch.setenv("COLUMNS", "80")
    assert cli.main(["help", "stock/show/item"]) == 0
    assert lines(capsys) == [
        "stock/show/item",
        "Type: string",
        "Default: required",
        'Description: The item\'s name, e.g. "nitrile gloves M".',
    ]


@pytest.mark.parametrize("flags", [[], ["--exact"]])
def test_help_for_a_path_that_is_not_there_returns_1_with_the_error(
    flags, stock, installed, capsys
):
    installed(stock=stock)
    assert cli.main(["help", *flags, "stock/count"]) == 1
    out, err = capsys.readouterr()
    assert out == ""
    assert err == (
        "[error:NotFound] stock has no action 'count'\n"
        'hint: the path "stock/?" lists its actions\n'
    )
    assert cli.main(["help", *flags, "shelf/"]) == 1
    assert capsys.readouterr().err == (
        "[error:NotFound] no package 'shelf' is installed here\n"
        "hint: installed: skill, stock\n"
    )


# --- a project that is a host of its own ----------------------------------------


def test_host_names_a_dispatch_of_the_project(project, installed, capsys):
    asked = installed(rough=Rough)
    assert cli.main(["check", "--host", "labhost:dispatch"]) == 0
    (said,) = lines(capsys)
    assert said.startswith(OK) and "(the initial message 30, 5 tools " in said
    # the host says which plugins it has: none is looked for
    assert asked == []


def test_host_names_a_function_that_returns_a_dispatch(project, capsys):
    assert cli.main(["check", "--host", "labhost:make"]) == 0
    (said,) = lines(capsys)
    assert said.startswith(OK) and "(the initial message 0, 5 tools " in said
    assert cli.main(["help", "--host", "labhost:make", "stock/set"]) == 0
    assert lines(capsys)[0] == (
        "stock/set (tool: create): Set how many of an item the lab has."
    )


def test_the_host_of_a_project_is_named_in_its_pyproject(project, capsys):
    (project / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "labhost:dispatch"\ncontract = "contract.json"\n',
        encoding="utf-8",
    )
    index = project / "skills" / "index.json"
    assert cli.main(["update"]) == 0
    assert lines(capsys)[:2] == [f"unchanged {index}", "wrote contract.json"]
    assert cli.main(["check"]) == 0
    assert "(the initial message 30, 5 tools " in lines(capsys)[0]
    assert cli.main(["help", "--exact", "stock/show/item"]) == 0
    assert lines(capsys) == [
        'stock/show/item (string; required): The item\'s name, e.g. "nitrile gloves M".'
    ]
    # the flag goes before the settings
    assert cli.main(["check", "--host", "labhost:make"]) == 0
    assert "(the initial message 0, 5 tools " in lines(capsys)[0]


def test_the_host_of_a_project_is_checked_from_its_skill_files(project, capsys):
    (project / "skills" / "index.json").unlink()
    assert cli.main(["check", "--host", "labhost:make"]) == 1
    assert lines(capsys) == [
        "stock: skills/index.json is missing; run `mcp-dispatch update`",
        f"1{TO_FIX}",
    ]
    assert cli.main(["update", "--host", "labhost:make"]) == 0
    assert lines(capsys)[0] == f"wrote {project / 'skills' / 'index.json'}"


def test_the_host_of_a_project_without_a_plugin_is_told_so_with_its_own_group(
    project, capsys
):
    for command in ("check", "update"):
        assert cli.main([command, "--host", "labhost:bare", "--group", "x.y"]) == 1
        assert lines(capsys) == [NOTHING.format(group="lab.plugins")]


HOSTS = [
    # not "<module>:<name>"
    ("labhost", f"{FORM}'labhost'"),
    ("labhost.dispatch", f"{FORM}'labhost.dispatch'"),
    ("labhost:", f"{FORM}'labhost:'"),
    (":dispatch", f"{FORM}':dispatch'"),
    (":", f"{FORM}':'"),
    # a name that is not a Dispatch, nor returns one
    (
        "labhost:number",
        "labhost:number is not a Dispatch, nor a function that returns one",
    ),
    (
        "labhost:count",
        "labhost:count is not a Dispatch, nor a function that returns one",
    ),
    # a module that cannot be imported
    (
        "labhost_of_nobody:dispatch",
        "the host labhost_of_nobody:dispatch cannot be loaded: ModuleNotFoundError:"
        " No module named 'labhost_of_nobody'",
    ),
    (
        "brokenhost:dispatch",
        "the host brokenhost:dispatch cannot be loaded: ModuleNotFoundError: No"
        " module named 'nothing_of_the_kind'",
    ),
    # a function that raises
    (
        "labhost:closed",
        "the host labhost:closed cannot be loaded: RuntimeError: the store is closed",
    ),
    # a module without that name
    (
        "labhost:nothing",
        "the host labhost:nothing cannot be loaded: the module 'labhost' has no"
        " 'nothing'",
    ),
    # a name that is there, and an attribute that is not, further in: in the
    # host's function, in what its module imports
    (
        "labhost:typo",
        "the host labhost:typo cannot be loaded: AttributeError: 'Dispatch' object"
        " has no attribute 'registr'",
    ),
    (
        "slippedhost:dispatch",
        "the host slippedhost:dispatch cannot be loaded: AttributeError: module"
        " 'labhost' has no attribute 'nothing'",
    ),
]


def broken(project: Path) -> None:
    """Two more modules beside the host's: one that cannot be imported, one
    that asks another module for a name it does not have."""
    (project / "brokenhost.py").write_text(
        "import nothing_of_the_kind\n", encoding="utf-8"
    )
    (project / "slippedhost.py").write_text(
        "import labhost\n\ndispatch = labhost.nothing\n", encoding="utf-8"
    )
    importlib.invalidate_caches()


@pytest.mark.parametrize(("host", "said"), HOSTS)
def test_a_host_that_cannot_be_had_returns_1_with_what_is_wrong(
    project, capsys, host, said
):
    broken(project)
    for command in ("check", "update", "help"):
        assert cli.main([command, "--host", host]) == 1
        out, err = capsys.readouterr()
        # one line, and no traceback
        assert (out, err) == ("", f"{said}\n")


def test_the_host_named_in_the_pyproject_that_cannot_be_had_returns_1(project, capsys):
    (project / "pyproject.toml").write_text(
        '[tool.mcp-dispatch]\nhost = "labhost.dispatch"\n', encoding="utf-8"
    )
    assert cli.main(["check"]) == 1
    assert capsys.readouterr() == ("", f"{FORM}'labhost.dispatch'\n")


@pytest.mark.parametrize(("host", "said"), HOSTS)
def test_load_raises_a_host_error_for_a_host_that_cannot_be_had(project, host, said):
    broken(project)
    with pytest.raises(cli.HostError) as caught:
        cli.load(host, GROUP)
    assert str(caught.value) == said
    # an error for whoever calls `load`, not the end of the process
    assert not issubclass(cli.HostError, (SystemExit, PluginError))


def test_load_gives_the_host_a_project_names_or_one_of_what_is_installed(
    project, installed
):
    asked = installed(rough=Rough)
    made = cli.load(None, "lab.plugins")
    assert isinstance(made, Dispatch) and made.group == "lab.plugins"
    assert sorted(made.registry.packages) == ["rough", "skill"]
    assert asked == ["lab.plugins"]
    # a host of the project says which plugins it has: the group is not asked
    named = cli.load("labhost:dispatch", "lab.plugins")
    assert named is sys.modules["labhost"].dispatch
    assert sorted(cli.load("labhost:make", GROUP).registry.packages) == [
        "skill",
        "stock",
    ]
    assert asked == ["lab.plugins"]


def test_a_plugin_the_projects_host_cannot_load_returns_1_with_the_plugins_message(
    project, installed, capsys
):
    installed(gone=ImportError("No module named 'gone'"))
    said = "the plugin 'gone' (gone:Plugin) cannot be loaded: No module named 'gone'"
    for command in ("check", "update", "help"):
        assert cli.main([command, "--host", "labhost:found"]) == 1
        assert capsys.readouterr() == ("", f"{said}\n")
    with pytest.raises(PluginError) as caught:
        cli.load("labhost:found", GROUP)
    assert str(caught.value) == said


def test_check_update_help_and_guide_never_import_fastembed(project):
    # Include a kindless example so that check has to resolve a search
    # with both the stock plugin and the built-in guides.
    skill = project / "skills" / "keep-stock.md"
    with skill.open("a", encoding="utf-8") as f:
        f.write('\nsearch {"q": "the last box of gloves"}\n')
    script = """
import sys

def forbid_model(event, args):
    if event == "import" and args[0] == "fastembed":
        raise SystemExit("imported fastembed")

sys.addaudithook(forbid_model)
from mcp_dispatch import cli
for command in ("update", "check", "help"):
    assert cli.main([command, "--host", "labhost:make"]) == 0
assert cli.main(["guide"]) == 0
"""
    subprocess.run([sys.executable, "-c", script], cwd=project, check=True)
