"""One static read supplies the other checks with owned files and syntax."""

import pytest

from mcp_dispatch.standard import _tree
from mcp_dispatch.standard._inputs import Snapshot


@pytest.fixture
def project():
    return {
        "src/pkg/__init__.py": b'__all__ = []\nraise RuntimeError("no imports")',
        "src/pkg/py.typed": b"",
        "src/pkg/a.py": b"",
        "tests/test_first.py": b"class TestClass:\n    @staticmethod\n    def test_case():\n        pass\n",
        "pyproject.toml": b'[project]\nname="package"\n[tool.mcp-dispatch.standard]\nlayers=[["a"]]',
    }


def tree(files):
    return _tree.read(Snapshot(files, None, None, ()))


def test_syntax_is_consumed_without_importing_code(project):
    """Registration and docstring analysis do not run the package initializer."""
    current = tree(project)
    assert current.inventory.rows == ()
    assert current.counts["src/pkg/__init__.py"] == 2
    assert not _tree.docstrings(current, {"tests/test_first.py": frozenset({1})})
    (problem,) = _tree.docstrings(current, {"tests/test_first.py": frozenset({2, 4})})
    assert problem.symbol == "TestClass.test_case"
    assert problem.unit == "package"


@pytest.mark.parametrize("file", ["tests/test_first.py", "src/pkg/a.py"])
def test_failed_parse_does_not_remove_ownership(project, file):
    """One broken source blocks exports, a broken test alone does not."""
    project[file] = b"# line one\nif :\n"
    current = tree(project)
    issue = next(
        i for i in current.breaches if i.check == "form.parse" and i.file == file
    )
    assert "line 2" in issue.text
    if file.startswith("tests/"):
        assert current.layout.tests[file] == "package"
        assert current.unreadable["tests.docstring"] == file
        assert current.inventory.rows == ()
    else:
        assert current.layout.sources[file] == "package"
        assert current.unreadable["report.doors"] == file
        assert current.inventory.rows is None


@pytest.mark.parametrize(
    "name", ["src/pkg/a/__init__.py", "src/stray.py", "src/pkg/bad-name.py"]
)
def test_ambiguous_modules_cannot_authorize_removals(project, name):
    """A bad source path makes the static inventory incomplete."""
    project[name] = b""
    current = tree(project)
    assert any(i.check == "form.layout" and i.file == name for i in current.breaches)
    assert current.inventory.rows is None


@pytest.mark.parametrize(
    "declaration",
    [
        b'[tool.hatch.build.targets.wheel]\npackages=["src/pkg","other/extra"]',
        b'[tool.setuptools.packages.find]\nwhere=["other"]',
    ],
)
def test_secondary_roots_share_the_inventory(project, declaration):
    """Build declarations expose Python files beyond src/."""
    project["pyproject.toml"] += b"\n" + declaration
    project["other/extra/__init__.py"] = b'__all__ = ["VALUE"]\nVALUE = 1'
    current = tree(project)
    assert current.roots == {"src/pkg", "other/extra"}
    assert current.inventory.rows == ('names:extra.VALUE = "1"',)
    assert any(i.file == "other/extra/py.typed" for i in current.breaches)


def test_absent_and_malformed_settings_produce_a_partial_read(project):
    """The parser retains the independent source findings."""
    project["pyproject.toml"] = b"not valid toml"
    current = tree(project)
    assert current.unreadable["report.doors"] == "pyproject.toml"
    assert current.unreadable["layers.down"] == "pyproject.toml"
    assert len(current.sources) == 2
