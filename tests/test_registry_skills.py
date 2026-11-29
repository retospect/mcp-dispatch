"""The registry and the skills its plugins ship: where they are read from, the
package `skill` that lists and reads them, the search over them, the help."""

from __future__ import annotations

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from mcp_dispatch import (
    CREATE,
    GET,
    Bound,
    DispatchError,
    Help,
    Plugin,
    PluginError,
    Registry,
    Tool,
    action,
    build_registry,
    searches,
)
from mcp_dispatch import registry as registry_module
from mcp_dispatch.skills import index_text, scan
from tests.helpers import Point, shipping, write_skill

LEND = (
    "# Lend a book\n\n"
    '1. Find the book: search {"q": "dune", "t": "book"}\n'
    '2. See that it is there: get {"path": "shelf/show", "book": "b1"}\n'
    '3. Lend it: create {"path": "shelf/lend", "book": "b1", "to": "mira"}'
)
LEND_LINE = (
    "- lend-a-book (shelf): Lend a book: record who borrowed a book and get it back"
)
FIND_LINE = "- find-a-book (shelf): Find a book: look a book up by a word of its title"
COUNT_LINE = "- count-the-shelf (shelf): Count the shelf: how many books there are"
READ_ONE = 'next: get {"path": "skill/get", "name": "<name>"} reads one'
UNASKED = (
    "How-to guides that fit what you asked for (read one with"
    ' get {"path": "skill/get", "name": "<name>"}):'
)
NAME = (
    "a skill's name is its file's name: lower case words with hyphens (a-z, 0-9,"
    " - and _), e.g. lend-a-book.md; rename the file"
)


class Shelf(Plugin):
    """Books on a shelf."""

    @action(GET)
    def show(self, call: Any, *, book: str) -> str:
        """Show a book.

        Args:
            book: The book's id, e.g. "b1".
        """
        return f"showing {book}"

    @action(CREATE)
    def lend(self, call: Any, *, book: str, to: str) -> str:
        """Lend a book.

        Args:
            book: The book's id, e.g. "b1".
            to: Who gets it, e.g. "mira".
        """
        return f"{book} lent to {to}"


class Catalogue(Plugin):
    """Books by their words."""

    @searches(kinds=["book"])
    def find(self, call: Any, *, q: str) -> str:
        """Find books.

        Args:
            q: Words, e.g. "dune".
        """
        return f"books for {q}"


class Attic(Plugin):
    """Whatever nobody else finds."""

    @searches()
    def find(self, call: Any, *, q: str, t: str | None = None) -> str:
        """Find anything.

        Args:
            q: Words, e.g. "dune".
            t: The kind, e.g. "map".
        """
        return f"{t or 'things'} for {q}"


class Guides(Plugin):
    """Guides that are kept elsewhere."""

    @searches(kinds=["skill"])
    def find(self, call: Any, *, q: str) -> str:
        """Find guides.

        Args:
            q: Words, e.g. "dune".
        """
        return f"guides for {q}"


def write_index(directory: Path, tools: tuple[str, ...] | None = None) -> Path:
    found, problems = scan("any", directory, tools or tuple(Registry().tools))
    assert problems == []
    index = directory / "index.json"
    index.write_text(index_text(found), encoding="utf-8")
    return index


@pytest.fixture
def skills_dir(tmp_path: Path) -> Path:
    """Three skill files, and no index yet."""
    directory = tmp_path / "skills"
    write_skill(
        directory,
        "lend-a-book",
        answers=["how do I lend a book to someone?", "who has a book right now?"],
        body=LEND,
    )
    write_skill(
        directory,
        "find-a-book",
        title="Find a book",
        summary="look a book up by a word of its title",
        answers=["where is a book?"],
        body='Look at it: get {"path": "shelf/show", "book": "b1"}',
    )
    write_skill(
        directory,
        "count-the-shelf",
        title="Count the shelf",
        summary="how many books there are",
        answers=["how many books do we have?"],
        body="Count them by hand.",
    )
    return directory


@pytest.fixture
def registry(skills_dir: Path) -> Registry:
    """A host as it runs: the shelf, its three skills, their index."""
    write_index(skills_dir)
    found = Registry(skill_search="words")
    found.register("shelf", shipping(Shelf, skills_dir))
    return found


def run(found: Help | Bound) -> str:
    assert isinstance(found, Bound)
    return found.run(None)


def refused(registry: Registry, tool: str, arguments: dict) -> DispatchError:
    with pytest.raises(DispatchError) as caught:
        run(registry.resolve(tool, arguments))
    return caught.value


# --- where the skills are read from ---------------------------------------------


def test_a_plugins_skills_are_in_the_directory_beside_its_module(stock, tmp_path):
    assert stock.skills_dir() == tmp_path / "reference" / "skills"
    assert Shelf.skills_dir() is None  # this file has no `skills/` beside it
    registry = Registry()
    registry.register("stock", stock)
    registry.register("shelf", Shelf)
    assert list(registry.skills) == ["keep-stock"]
    assert registry.skills["keep-stock"].package == "stock"
    assert registry.packages["stock"].skills_dir == tmp_path / "reference" / "skills"
    assert registry.packages["shelf"].skills_dir is None


def test_a_class_that_no_file_defines_registers_without_skills(monkeypatch):
    source = 'class Made(Plugin):\n    """Made where there is no file."""\n'
    # made by `exec` with nothing but the names it needs
    names: dict[str, Any] = {"Plugin": Plugin}
    exec(source, names)
    assert names["Made"].__module__ == "builtins"
    # made by `exec` in a module that is not a file
    module = types.ModuleType("nowhere")
    monkeypatch.setitem(sys.modules, "nowhere", module)
    module.__dict__["Plugin"] = Plugin
    exec(source, module.__dict__)
    assert module.Made.__module__ == "nowhere"
    # made by `type`, and said to be of a module that has no file
    built = type("Built", (Plugin,), {"__doc__": "Built.", "__module__": "builtins"})
    registry = Registry()
    for name, cls in (
        ("made", names["Made"]),
        ("moved", module.Made),
        ("built", built),
    ):
        assert cls.skills_dir() is None
        registry.register(name, cls)
        assert registry.packages[name].skills_dir is None
    assert sorted(registry.packages) == ["built", "made", "moved", "skill"]
    assert registry.skills == {} and registry.skill_problems == []


def test_a_running_host_reads_the_index_and_no_skill_file(skills_dir):
    write_index(skills_dir)
    for file in skills_dir.glob("*.md"):
        file.write_text("no header any more", encoding="utf-8")
    registry = Registry()
    assert registry.skills_from == "index"
    registry.register("shelf", shipping(Shelf, skills_dir))
    assert list(registry.skills) == ["count-the-shelf", "find-a-book", "lend-a-book"]
    skill = registry.skills["lend-a-book"]
    assert (skill.name, skill.package, skill.title) == (
        "lend-a-book",
        "shelf",
        "Lend a book",
    )
    assert skill.answers == (
        "how do I lend a book to someone?",
        "who has a book right now?",
    )
    assert skill.uses == ("search", "shelf/show", "shelf/lend")
    assert skill.file == skills_dir / "lend-a-book.md"
    assert registry.skill_problems == []


def test_skill_files_without_an_index_stop_the_registration(skills_dir):
    registry = Registry()
    with pytest.raises(ValueError) as caught:
        registry.register("shelf", shipping(Shelf, skills_dir))
    assert str(caught.value) == (
        f"package 'shelf': {skills_dir / 'index.json'} is missing;"
        " run `mcp-dispatch update`"
    )
    assert "shelf" not in registry.packages and registry.skills == {}


def test_an_index_that_does_not_list_the_files_stops_the_registration(skills_dir):
    index = write_index(skills_dir)
    write_skill(skills_dir, "return-a-book")
    (skills_dir / "find-a-book.md").unlink()
    registry = Registry(skills_from="index")
    with pytest.raises(ValueError) as caught:
        registry.register("shelf", shipping(Shelf, skills_dir))
    assert str(caught.value) == (
        f"package 'shelf': {index} is out of date (not in it: return-a-book;"
        " no such file: find-a-book); run `mcp-dispatch update`"
    )
    assert "shelf" not in registry.packages and registry.skills == {}


def test_an_index_that_lists_a_name_that_is_no_skills_name_stops_the_registration(
    skills_dir, monkeypatch
):
    # written by hand: the updater writes no such name
    index = write_index(skills_dir)
    index.write_text(
        index.read_text(encoding="utf-8").replace("lend-a-book", "Lend-A-Book"),
        encoding="utf-8",
    )
    (skills_dir / "lend-a-book.md").rename(skills_dir / "Lend-A-Book.md")
    said = (
        f"package 'shelf': {index} lists Lend-A-Book: a skill's name is its file's"
        " name: lower case words with hyphens (a-z, 0-9, - and _), e.g."
        " lend-a-book.md; rename the file and run `mcp-dispatch update`"
    )
    registry = Registry()
    with pytest.raises(ValueError) as caught:
        registry.register("shelf", shipping(Shelf, skills_dir))
    assert str(caught.value) == said
    assert "shelf" not in registry.packages and registry.skills == {}
    # found as a plugin, it stops the start
    points = [Point("shelf", shipping(Shelf, skills_dir))]
    monkeypatch.setattr(registry_module, "entry_points", lambda group: points)
    with pytest.raises(PluginError) as stopped:
        Registry().load_entry_points()
    assert str(stopped.value) == (
        f"the plugin 'shelf' (shelf:Plugin) cannot be loaded: {said}"
    )
    # read from the files, the file is the problem and the others are skills
    registry = Registry(skills_from="files")
    registry.register("shelf", shipping(Shelf, skills_dir))
    assert sorted(registry.skills) == ["count-the-shelf", "find-a-book"]
    assert registry.skill_problems == [f"shelf: skills/Lend-A-Book.md: {NAME}"]


def test_a_stale_index_stops_the_start_and_names_the_plugin(skills_dir, monkeypatch):
    points = [Point("shelf", shipping(Shelf, skills_dir))]
    monkeypatch.setattr(registry_module, "entry_points", lambda group: points)
    with pytest.raises(PluginError) as caught:
        Registry().load_entry_points()
    assert str(caught.value) == (
        "the plugin 'shelf' (shelf:Plugin) cannot be loaded: package 'shelf':"
        f" {skills_dir / 'index.json'} is missing; run `mcp-dispatch update`"
    )


@pytest.mark.parametrize("source", ["index", "files"])
def test_a_skills_directory_with_no_skill_file_needs_no_index(tmp_path, source):
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "README.txt").write_text("to come", encoding="utf-8")
    registry = Registry(skills_from=source)
    registry.register("shelf", shipping(Shelf, tmp_path / "skills"))
    assert registry.skills == {} and registry.skill_problems == []
    assert registry.packages["shelf"].skills_dir == tmp_path / "skills"


def test_read_from_the_files_the_skills_need_no_index(skills_dir):
    registry = Registry(skills_from="files")
    assert registry.skills_from == "files"
    registry.register("shelf", shipping(Shelf, skills_dir))
    assert sorted(registry.skills) == ["count-the-shelf", "find-a-book", "lend-a-book"]
    assert registry.skills["lend-a-book"].uses == ("search", "shelf/show", "shelf/lend")
    assert registry.skill_problems == []


def test_read_from_the_files_a_stale_index_is_not_obeyed(skills_dir):
    write_index(skills_dir)
    write_skill(skills_dir, "return-a-book", title="Return a book")
    write_skill(skills_dir, "lend-a-book", title="Lend two books")
    (skills_dir / "find-a-book.md").unlink()
    registry = Registry(skills_from="files")
    registry.register("shelf", shipping(Shelf, skills_dir))
    assert sorted(registry.skills) == [
        "count-the-shelf",
        "lend-a-book",
        "return-a-book",
    ]
    assert registry.skills["lend-a-book"].title == "Lend two books"


def test_read_from_the_files_a_broken_skill_is_left_out_and_what_is_wrong_is_kept(
    skills_dir,
):
    (skills_dir / "broken.md").write_text("# no header\n", encoding="utf-8")
    write_skill(skills_dir, "half", body='get {"path": }')
    registry = Registry(skills_from="files")
    registry.register("shelf", shipping(Shelf, skills_dir))
    assert sorted(registry.skills) == ["count-the-shelf", "find-a-book", "lend-a-book"]
    assert registry.skill_problems == [
        "shelf: skills/broken.md: the file does not start with a header (a line `---`)",
        'shelf: skills/half.md: the example `get {"path": }` is not JSON:'
        " Expecting value at `}`",
    ]
    # each plugin's are added
    other = skills_dir.parent / "other"
    other.mkdir()
    (other / "torn.md").write_text("---\ntitle: Torn\n", encoding="utf-8")
    registry.register("catalogue", shipping(Catalogue, other))
    assert registry.skill_problems[2:] == [
        "catalogue: skills/torn.md: the header is not closed (a second line `---`)"
    ]


def test_read_from_the_files_a_skill_whose_file_is_not_named_in_lower_case_is_left_out(
    skills_dir,
):
    write_skill(skills_dir, "Keep-Stock")
    registry = Registry(skills_from="files")
    registry.register("shelf", shipping(Shelf, skills_dir))
    assert sorted(registry.skills) == ["count-the-shelf", "find-a-book", "lend-a-book"]
    assert registry.skill_problems == [f"shelf: skills/Keep-Stock.md: {NAME}"]


@pytest.mark.parametrize("source", ["index", "files"])
def test_the_skills_come_by_their_names_wherever_they_are_read_from(tmp_path, source):
    directory = tmp_path / "skills"
    # as a file `lend-a-book.md` sorts before `lend.md`, as a name after `lend`
    for name in ("lend_twice", "lend2", "lend-a-book", "lend"):
        write_skill(directory, name, title=f"The skill {name}")
    assert sorted(file.name for file in directory.glob("*.md"))[:2] == [
        "lend-a-book.md",
        "lend.md",
    ]
    write_index(directory)
    registry = Registry(skills_from=source)
    registry.register("shelf", shipping(Shelf, directory))
    names = ["lend", "lend-a-book", "lend2", "lend_twice"]
    assert list(registry.skills) == names
    assert registry.help("shelf").splitlines()[-2] == (
        "skills: lend, lend-a-book, lend2, lend_twice"
    )
    listed = run(registry.resolve("get", {"path": "skill/list"})).splitlines()
    assert listed == [
        *(
            f"- {name} (shelf): The skill {name}: record who borrowed a book and"
            " get it back"
            for name in names
        ),
        READ_ONE,
    ]


def test_a_registry_reads_skills_from_where_the_module_says_unless_it_is_told(
    skills_dir, monkeypatch
):
    monkeypatch.setattr(registry_module, "entry_points", lambda group: ())
    assert registry_module.default_skills_from == "index"
    assert Registry().skills_from == "index"
    assert build_registry().skills_from == "index"
    monkeypatch.setattr(registry_module, "default_skills_from", "files")
    registry = Registry()
    assert registry.skills_from == "files"
    registry.register("shelf", shipping(Shelf, skills_dir))  # there is no index
    assert len(registry.skills) == 3
    assert build_registry().skills_from == "files"
    assert Registry(skills_from="index").skills_from == "index"
    assert build_registry(skills_from="index").skills_from == "index"


def test_two_plugins_cannot_ship_a_skill_of_the_same_name(registry, tmp_path):
    other = tmp_path / "other"
    write_skill(other, "lend-a-book", title="Lend a record")
    write_skill(other, "sell-a-book")
    write_index(other)
    with pytest.raises(ValueError) as caught:
        registry.register("catalogue", shipping(Catalogue, other))
    assert str(caught.value) == (
        "package 'catalogue': a skill called 'lend-a-book' exists already"
        " (from 'shelf')"
    )
    # nothing of the plugin that was refused is installed
    assert "catalogue" not in registry.packages
    assert sorted(registry.skills) == ["count-the-shelf", "find-a-book", "lend-a-book"]
    assert registry.skills["lend-a-book"].title == "Lend a book"


# --- what a host and the help ask of them ---------------------------------------


def test_a_path_knows_the_skills_whose_example_calls_name_it(registry):
    assert registry.used_by("shelf/lend") == ["lend-a-book"]
    assert registry.used_by("shelf/show") == ["find-a-book", "lend-a-book"]
    assert registry.used_by("search") == ["lend-a-book"]
    assert registry.used_by("shelf/remove") == []


def test_the_skills_that_fit_a_task_come_best_first_and_two_at_most(registry):
    def best(q: str, **limit: int) -> list[str]:
        return [skill.name for skill in registry.best_skills(q, **limit)]

    task = "lend, find or count a book"
    assert best(task) == ["lend-a-book", "find-a-book"]
    assert best(task, limit=5) == ["lend-a-book", "find-a-book", "count-the-shelf"]
    assert best(task, limit=1) == ["lend-a-book"]
    assert best(task, limit=0) == best(task, limit=-1) == []
    assert best("repair a bicycle") == []
    assert Registry().best_skills(task) == []


def test_the_help_of_an_action_names_the_skills_that_use_it(registry):
    assert registry.help("shelf/lend").splitlines()[-1] == (
        "Skills that use it: lend-a-book"
    )
    assert registry.help("shelf/show").splitlines()[-1] == (
        "Skills that use it: find-a-book, lend-a-book"
    )
    assert "Skills that use it" not in registry.help("skill/list")
    # the search is used by a skill too; its help names the kinds, not the skills
    assert "Skills that use it" not in registry.help("search")


def test_the_help_of_a_package_names_its_skills(registry):
    assert registry.help("shelf").splitlines()[-2:] == [
        "skills: count-the-shelf, find-a-book, lend-a-book",
        'next: "shelf/<action>?" shows an action\'s arguments',
    ]
    assert "skills:" not in registry.help("skill")
    registry.register("catalogue", Catalogue)
    assert "skills:" not in registry.help("catalogue")


def test_the_help_of_a_package_names_the_search_only_where_its_search_takes_part(
    registry,
):
    package = [
        "skill: How-to guides: which calls to make for a task, in which order,"
        " and why.",
        "through `get`:",
        "- skill/get: Read one how-to guide.",
        "- skill/list: List every how-to guide installed here.",
        "found through the `search` tool: skill",
        'next: "skill/<action>?" shows an action\'s arguments',
    ]
    assert registry.help("skill").splitlines() == package
    # on a host without skills the skills are not searched, and no line says so
    bare = Registry()
    assert bare.help("skill").splitlines() == [*package[:4], package[5]]
    # a plugin's search always takes part
    bare.register("catalogue", Catalogue)
    bare.register("attic", Attic)
    assert bare.help("catalogue").splitlines()[1] == (
        "found through the `search` tool: book"
    )
    assert bare.help("attic").splitlines()[1] == (
        "found through the `search` tool: any kind"
    )
    assert "found through" not in bare.help("skill")


# --- the package `skill` --------------------------------------------------------


def test_skill_list_names_every_skill_its_package_and_what_it_is_for(registry):
    assert run(registry.resolve("get", {"path": "skill/list"})) == "\n".join(
        [COUNT_LINE, FIND_LINE, LEND_LINE, READ_ONE]
    )


def test_skill_get_returns_the_text_of_a_skill_without_its_header(registry, skills_dir):
    def get(name: str) -> str:
        return run(registry.resolve("get", {"path": "skill/get", "name": name}))

    assert get("lend-a-book") == LEND
    assert get(" Lend-A-Book ") == LEND
    # the file is read when the skill is asked for, not when the host starts
    write_skill(skills_dir, "lend-a-book", body="Ask twice.")
    assert get("lend-a-book") == "Ask twice."


def test_skill_get_for_a_name_that_is_not_there_names_the_list(registry):
    err = refused(registry, "get", {"path": "skill/get", "name": "sell-a-book"})
    assert (err.code, err.message) == ("NotFound", "no skill is called 'sell-a-book'")
    assert err.hint == 'get {"path": "skill/list"} lists them'
    assert err.render() == (
        "[error:NotFound] no skill is called 'sell-a-book'\n"
        'hint: get {"path": "skill/list"} lists them'
    )
    # the skills are read, never written
    err = refused(registry, "create", {"path": "skill/get", "name": "lend-a-book"})
    assert "skill/get goes through the `get` tool, not `create`" in err.message
    err = refused(registry, "get", {"path": "skill/get"})
    assert err.message == "skill/get: `name` is missing"


def test_a_search_for_the_kind_skill_ranks_the_skills(registry):
    def search(**arguments: Any) -> str:
        return run(registry.resolve("search", {"t": "skill", **arguments}))

    assert search(q="how do I lend a book?") == "\n".join(
        [LEND_LINE, FIND_LINE, READ_ONE]
    )
    assert search(q="how many books?") == "\n".join([COUNT_LINE, READ_ONE])
    # alike, they come by name; `limit` cuts the list, to one at the least
    assert search(q="a book", limit=1) == "\n".join([FIND_LINE, READ_ONE])
    assert search(q="a book", limit=0) == "\n".join([FIND_LINE, READ_ONE])
    assert search(q="a book", limit=2) == "\n".join([FIND_LINE, LEND_LINE, READ_ONE])
    err = refused(registry, "search", {"t": "skill"})
    assert err.message == "search: `q` is missing"
    assert err.hint == 'search(q, t=null, limit=5); the path "search?" explains them'


def test_a_search_that_no_skill_matches_names_the_list(registry):
    for q in ("repair a bicycle", "how do I do this?", ""):
        assert run(registry.resolve("search", {"q": q, "t": "skill"})) == (
            'No skill matches.\nnext: get {"path": "skill/list"} lists them all'
        )


def test_a_search_without_a_kind_is_one_for_guides_where_they_alone_answer(registry):
    # as if `t` had named them: one shared word is enough
    assert run(registry.resolve("search", {"q": "count the shelf"})) == "\n".join(
        [COUNT_LINE, READ_ONE]
    )
    assert run(registry.resolve("search", {"q": "count"})) == "\n".join(
        [COUNT_LINE, READ_ONE]
    )
    assert run(registry.resolve("search", {"q": "repair a bicycle"})) == (
        'No skill matches.\nnext: get {"path": "skill/list"} lists them all'
    )
    # also where the other package does not take what was sent: `limit` is
    # the skills' argument only
    registry.register("catalogue", Catalogue)
    assert run(registry.resolve("search", {"q": "count", "limit": 3})) == "\n".join(
        [COUNT_LINE, READ_ONE]
    )


def test_beside_other_answers_a_guide_is_named_only_when_it_fits_well(registry):
    registry.register("catalogue", Catalogue)
    # two words of the task: the guide is named after the other answers
    assert run(registry.resolve("search", {"q": "count the shelf"})) == (
        f"[catalogue]\nbooks for count the shelf\n\n[skill]\n{UNASKED}\n{COUNT_LINE}"
    )
    # one word, or none: the search is the other package's alone, and no
    # line says that no guide matches
    for q in ("count", "the shelf", "dune", ""):
        found = registry.resolve("search", {"q": q})
        assert isinstance(found, Bound) and found.others == ()
        assert run(found) == f"books for {q}"
    # asked for, one word is enough
    assert run(registry.resolve("search", {"q": "count", "t": "skill"})) == "\n".join(
        [COUNT_LINE, READ_ONE]
    )
    assert run(registry.resolve("search", {"q": "dune", "t": "book"})) == (
        "books for dune"
    )
    assert registry.help("search").splitlines()[1] == (
        "Kinds: book (catalogue); skill (skill)"
    )


def test_a_search_for_something_else_names_three_guides_at_most(skills_dir):
    for n in range(5):
        write_skill(skills_dir, f"mend-a-book-{n}")
    write_index(skills_dir)
    registry = Registry(skill_search="words")
    registry.register("shelf", shipping(Shelf, skills_dir))
    registry.register("catalogue", Catalogue)
    answer = run(registry.resolve("search", {"q": "mend a book"}))
    assert answer.count("- mend-a-book-") == 3
    asked = run(registry.resolve("search", {"q": "mend a book", "t": "skill"}))
    assert asked.count("- mend-a-book-") == 5


def test_with_a_skill_the_skill_package_is_shown(registry):
    assert [package.name for package in registry.shown()] == ["shelf", "skill"]
    assert (
        "- skill: How-to guides: which calls to make for a task, in which order,"
        " and why." in registry.help("").splitlines()
    )
    assert "[skill] Find how-to guides for a task described in your own words." in (
        registry.help("search")
    )
    assert list(registry.contract()["search"]) == ["skill"]
    err = refused(registry, "get", {"path": "books/show"})
    assert err.hint == "installed: shelf, skill"


def test_without_a_skill_the_skill_package_is_not_shown_and_not_searched():
    registry = Registry()
    registry.register("shelf", Shelf)
    assert [package.name for package in registry.shown()] == ["shelf"]
    assert registry.help("").splitlines()[:2] == [
        "Packages installed here:",
        "- shelf: Books on a shelf.",
    ]
    assert "skill" not in registry.help("")
    assert refused(registry, "get", {"path": "books/show"}).hint == "installed: shelf"
    # there is nothing to search
    assert registry.searchers() == []
    err = refused(registry, "search", {"q": "lend a book"})
    assert err.render() == "[error:NotFound] nothing installed here can be searched"
    with pytest.raises(DispatchError, match="nothing installed here can be searched"):
        registry.help("search")
    # where another package searches, the skills take no part in it
    registry.register("catalogue", Catalogue)
    assert run(registry.resolve("search", {"q": "lend a book"})) == (
        "books for lend a book"
    )
    assert [found.package for found in registry.searchers()] == ["catalogue"]
    assert registry.help("search").splitlines()[1] == "Kinds: book (catalogue)"
    assert "[skill]" not in registry.help("search")
    assert list(registry.contract()["search"]) == ["catalogue"]
    # the kinds a refusal names are those that are searched
    err = refused(registry, "search", {"q": "lend a book", "t": "film"})
    assert err.render() == (
        "[error:NotFound] nothing installed here finds the kind 'film'\n"
        "hint: kinds: book"
    )


def test_a_plugin_that_finds_the_kind_skill_answers_alone_where_no_skill_is_installed():
    registry = Registry()
    registry.register("guides", Guides)
    found = registry.resolve("search", {"q": "lend a book", "t": "skill"})
    assert isinstance(found, Bound) and found.others == ()
    assert found.action.package == "guides"
    # no part `[skill]` that says there are none
    assert run(found) == "guides for lend a book"
    assert run(registry.resolve("search", {"q": "lend a book"})) == (
        "guides for lend a book"
    )
    assert registry.help("search").splitlines()[1] == "Kinds: skill (guides)"
    # the built-in package's `limit` is no argument here
    err = refused(registry, "search", {"q": "lend", "t": "skill", "limit": 2})
    assert err.render() == (
        "[error:BadInput] search: unknown argument `limit`\n"
        'hint: search(q); the path "search?" explains them'
    )
    # two plugins that find the kind answer, each under its name
    registry.register("manuals", Guides)
    assert run(registry.resolve("search", {"q": "lend", "t": "skill"})) == (
        "[guides]\nguides for lend\n\n[manuals]\nguides for lend"
    )


def test_a_plugin_that_finds_the_kind_skill_answers_with_the_skills_that_are_installed(
    registry,
):
    registry.register("guides", Guides)
    assert run(registry.resolve("search", {"q": "count the shelf", "t": "skill"})) == (
        f"[guides]\nguides for count the shelf\n\n[skill]\n{COUNT_LINE}\n{READ_ONE}"
    )
    assert registry.help("search").splitlines()[1] == (
        "Kinds: skill (guides); skill (skill)"
    )


def test_a_search_for_the_kind_skill_is_answered_where_no_skill_is_installed():
    # what a host tells an assistant first names this search (SKILL_SEARCH)
    registry = Registry()
    none = "No skills are installed here."
    for kind in ("skill", " Skill "):
        found = registry.resolve("search", {"q": "lend a book", "t": kind})
        assert isinstance(found, Bound) and found.others == ()
        assert found.action.package == "skill"
        assert found.params == {"q": "lend a book", "t": kind}
        assert run(found) == none
    # whatever else is installed: the kind `skill` is the skill package's, also
    # where another package takes any kind
    registry.register("shelf", Shelf)
    registry.register("catalogue", Catalogue)
    registry.register("attic", Attic)
    assert run(registry.resolve("search", {"q": "lend a book", "t": "skill"})) == none
    assert run(registry.resolve("search", {"q": "lend a book", "t": "map"})) == (
        "map for lend a book"
    )
    # without `t` the skills still take no part
    assert run(registry.resolve("search", {"q": "lend a book"})) == (
        "[attic]\nthings for lend a book\n\n[catalogue]\nbooks for lend a book"
    )
    assert [found.package for found in registry.searchers()] == ["attic", "catalogue"]
    # the arguments are checked as where there are skills
    err = refused(registry, "search", {"t": "skill"})
    assert err.message == "search: `q` is missing"
    assert err.hint == 'search(q, t=null, limit=5); the path "search?" explains them'


def test_without_a_skill_the_paths_of_the_skill_package_answer_all_the_same():
    registry = Registry()
    assert run(registry.resolve("get", {"path": "skill/list"})) == (
        "No skills are installed here."
    )
    err = refused(registry, "get", {"path": "skill/get", "name": "lend-a-book"})
    assert err.code == "NotFound"
    assert registry.help("skill/get").startswith(
        "skill/get (tool: get): Read one how-to guide."
    )
    assert sorted(registry.contract()) == ["search", "skill/get", "skill/list"]


def test_the_skill_package_names_the_hosts_own_reading_tool(tmp_path):
    class Guides(Plugin):
        """Nothing but how-to guides."""

    tools = [Tool("write", "Writes."), Tool("read", "Reads.", writes=False)]
    directory = tmp_path / "skills"
    write_skill(directory, "lend-a-book", body='First read {"path": "skill/list"}.')
    write_index(directory, ("write", "read", "search"))
    registry = Registry(tools, skill_search="words")
    registry.register("guides", shipping(Guides, directory))
    assert registry.skills["lend-a-book"].uses == ("skill/list",)
    read_one = 'next: read {"path": "skill/get", "name": "<name>"} reads one'
    assert run(registry.resolve("read", {"path": "skill/list"})).splitlines()[-1] == (
        read_one
    )
    answer = run(registry.resolve("search", {"q": "lend", "t": "skill"}))
    assert answer.splitlines()[-1] == read_one
    assert run(registry.resolve("search", {"q": "repair", "t": "skill"})) == (
        'No skill matches.\nnext: read {"path": "skill/list"} lists them all'
    )
    err = refused(registry, "read", {"path": "skill/get", "name": "sell-a-book"})
    assert err.hint == 'read {"path": "skill/list"} lists them'
    assert registry.help("skill/list").splitlines()[-2:] == [
        'Example: read {"path": "skill/list"}',
        "Skills that use it: lend-a-book",
    ]
