"""The rule limits come from the toolchain even in a hostile project."""

import ast
import subprocess
from pathlib import Path

import pytest

from mcp_dispatch.standard._ruff import ruff_sizes
from mcp_dispatch.standard._source import Source


def source(text: str) -> Source:
    return Source("src/pkg/task.py", "storage", text, ast.parse(text))


@pytest.mark.contract
def test_the_parameter_limit_ignores_local_configuration_and_suppression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Five parameters pass and the sixth fails despite three suppressions."""
    monkeypatch.chdir(tmp_path)
    Path("ruff.toml").write_text(
        'lint.pylint.max-args = 12\nlint.ignore = ["PLR0913"]\n', encoding="utf-8"
    )
    module = source(
        "# ruff: noqa\n"
        "def fine(a, b, c, d, e): pass\n"
        "class Task:\n"
        "    async def save(self, a, b, c, d, e, f):  # noqa: PLR0913\n"
        "        pass\n"
    )
    (issue,) = ruff_sizes(module)
    assert (issue.check, issue.measured, issue.limit) == ("size.parameters", 6, 5)
    assert (issue.unit, issue.file, issue.symbol) == (
        "storage",
        module.file,
        "Task.save",
    )
    assert "Task.save" in issue.text
    assert {p.name for p in tmp_path.iterdir()} == {"ruff.toml"}


@pytest.mark.contract
def test_the_complexity_limit_is_inclusive() -> None:
    """Ruff counts an initial path and each branch in the nested function."""
    module = source(
        "def outer():\n"
        "    def save():\n"
        + "        if flag: save()\n" * 10
        + "def fine():\n"
        + "    if flag: fine()\n" * 9
    )
    findings = ruff_sizes(module)
    by_name = {item.symbol: item for item in findings}
    assert "fine" not in by_name
    issue = by_name["outer.save"]
    assert (issue.check, issue.measured, issue.limit) == ("size.complexity", 11, 10)


def test_an_unavailable_checker_never_gives_a_green_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing tool is an infrastructure error, even for an empty source."""
    monkeypatch.setattr("mcp_dispatch.standard._ruff._RUFF", Path("/missing/ruff"))
    with pytest.raises(FileNotFoundError, match="ruff"):
        ruff_sizes(source(""))


@pytest.mark.contract
def test_the_name_can_be_on_a_later_line_than_the_def_keyword() -> None:
    """A continuation places the diagnostic on the second physical line."""
    module = source("def " + chr(92) + "\n f(a, b, c, d, e, f): pass\n")
    (issue,) = ruff_sizes(module)
    assert issue.symbol == "f"


@pytest.mark.parametrize(
    ("status", "data", "failure"),
    [
        (2, "", "Ruff failed"),
        (1, "[]", "disagree"),
        (0, "[{}]", "disagree"),
        (1, '[{"code":"C901","message":"limit changed (8 > 7)"}]', "Unexpected"),
        (1, '[{"code":"PLR0913","message":"changed format"}]', "Unexpected"),
    ],
)
def test_inconsistent_tool_results_stop_the_check(
    status: int, data: str, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A changed limit or diagnostic cannot silently remove a breach."""
    result = subprocess.CompletedProcess(["ruff"], status, data, "unavailable")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: result)
    with pytest.raises(RuntimeError, match=failure):
        ruff_sizes(source("def save(): pass"))
