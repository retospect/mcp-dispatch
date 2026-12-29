"""One package directory serves scoped readers and the trusted importer."""

import hashlib
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from types import SimpleNamespace

import pytest

from mcp_dispatch import (
    Dispatch,
    FileDirectory,
    PackageFileHit,
    PackageFiles,
    Plugin,
    Registry,
    Tool,
    check,
    cli,
    package_file_plugin,
)
from mcp_dispatch._execution import local_host
from mcp_dispatch._render import render
from mcp_dispatch._scope import scoped
from tests.test_mcp import results

NAME = "almanac/reference/seasons.md"
BODY = "---\r\nAt the summer solstice our daylight lasts longest. ☀\r\n"
GET = {"path": "package-file/get"}
QUERY = {"q": "solstice", "t": "package-file"}
GUIDE = "find-package-files"


def source(root, indexed=("reference/",)):
    class Almanac(Plugin):
        """Published calendar resources."""

        package_files = PackageFiles(root, indexed)

    return Almanac


@pytest.fixture
def root(tmp_path):
    base = tmp_path / "files"
    (base / "reference").mkdir(parents=True)
    (base / "reference/seasons.md").write_bytes(BODY.encode())
    (base / "sample").write_bytes(b"\xff")
    (base / "reference2").write_bytes(b"solstice template")
    return base


def host(visible=lambda tool, path: True):
    return replace(local_host(lambda: nullcontext("caller")), visible=visible)


def assemble(root, find=None):
    dispatch = Dispatch(skill_search="words")
    dispatch.add("almanac", source(root))
    dispatch.add("package-file", package_file_plugin("get", find=find))
    return dispatch


def hit(name=NAME, text=BODY):
    return PackageFileHit(name, hashlib.sha256(text.encode()).hexdigest(), text)


def test_an_inherited_declaration_has_one_root_and_qualified_names(root):
    """Subclasses retain the source while the registration name disambiguates each path."""
    Wrapper = type("Wrapper", (source(root),), {"__module__": "other"})

    r = Registry()
    r.register("almanac", Wrapper)
    r.register("b", source(root, ("reference2",)))
    files = r.files
    assert isinstance(files, FileDirectory)
    assert files.names("almanac", "reference/") == (NAME,)
    assert files.names(prefix="b/ref") == ("b/reference/seasons.md", "b/reference2")
    assert len(files.names()) == 6
    assert files.read_text(NAME) == BODY
    assert files.read_bytes("almanac/sample") == b"\xff"
    with pytest.raises(UnicodeDecodeError):
        files.read_text("almanac/sample")
    snapshot = files.snapshot("almanac")
    assert snapshot == {NAME: BODY}
    with pytest.raises(TypeError):
        snapshot[NAME] = "edit"
    assert files.snapshot("b") == {"b/reference2": "solstice template"}
    with pytest.raises(FileNotFoundError):
        files.snapshot("disabled")


def test_only_the_requested_owner_loads_until_global_discovery(root, monkeypatch):
    """An unrelated broken entry point stays deferred through a targeted read."""
    loaded = []

    def load(name):
        loaded.append(name)
        if name == "broken":
            raise ImportError("plugin absent")
        return source(root)

    def entry(name):
        return SimpleNamespace(name=name, value=name, load=lambda: load(name))

    monkeypatch.setattr(
        "mcp_dispatch.registry.entry_points",
        lambda group: [entry("broken"), entry("almanac")],
    )
    r = Registry()
    r.load_entry_points()
    assert not loaded
    assert r.files.names("absent") == ()
    assert r.files.read_text(NAME) == BODY
    assert loaded == ["almanac"]
    assert len(r.files.names()) == 3
    assert loaded == ["almanac", "broken"]
    with pytest.raises(FileNotFoundError):
        r.files.snapshot("broken")


@pytest.mark.parametrize(
    "name",
    [
        "",
        "/absolute",
        "../secret",
        "a/.",
        "a//b",
        "a\\b",
        "a/b\u0000",
        "a/b\n",
        "a/..",
        "a/",
        "a",
        "A/x",
    ],
)
def test_invalid_names_cannot_escape_or_load_an_owner(name):
    """Reject noncanonical names before any filesystem lookup."""
    with pytest.raises(ValueError):
        Registry().files.read_bytes(name)


@pytest.mark.parametrize(
    "error", ["symlink", "fifo", "missing", "selector", "overlap", "control", "invalid"]
)
def test_check_quarantines_only_the_bad_contribution(root, error):
    """A malformed tree produces an operator diagnostic and leaves other owners readable."""
    d = Dispatch()
    other = root.parent / "good"
    other.mkdir()
    d.add("good", source(other, ()))
    plugin = source(root)
    if error == "symlink":
        (root / "link").symlink_to(root / "sample")
    elif error == "fifo":
        os.mkfifo(root / "pipe")
    elif error == "missing":
        root.rename(root.parent / "gone")
    elif error == "selector":
        plugin = source(root, ("missing/",))
    elif error == "overlap":

        class Overlap(Plugin):
            package_files = PackageFiles(root)

            @classmethod
            def skills_dir(cls):
                return root / "reference"

        plugin = Overlap
    elif error == "control":
        (root / "a\n").touch()
    else:
        plugin = source(root, ("../",))
    d.add("bad", plugin)
    assert any("bad: check the package file" in p for p in check.problems(d))
    assert d.registry.files.names() == ()
    assert d.registry.files.snapshot("good") == {}
    with pytest.raises(FileNotFoundError):
        d.registry.files.snapshot("bad")


def test_a_changed_inventory_needs_registration_and_bad_text_cannot_publish(root):
    """Edits are visible immediately and a changed file set invalidates the snapshot."""
    files = assemble(root).registry.files
    path = root / "reference/seasons.md"
    path.write_bytes(b"changed")
    assert files.read_text(NAME) == "changed"
    path.write_bytes(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        files.snapshot("almanac")
    path.unlink()
    assert NAME in files.names()
    with pytest.raises(OSError):
        files.snapshot("almanac")
    with pytest.raises(FileNotFoundError):
        files.read_text(NAME)
    (root / "reference/new.md").write_bytes(b"new")
    assert assemble(root).registry.files.snapshot("almanac") == {
        "almanac/reference/new.md": "new"
    }


@pytest.mark.parametrize("part", ["", "reference", "reference/seasons.md"])
def test_open_does_not_follow_a_substitution(root, part):
    """Directory descriptors and the final open reject substituted symlinks."""
    d = assemble(root)
    path = root / part
    moved = path.rename(root.parent / "moved")
    path.symlink_to(moved)
    with pytest.raises(OSError):
        d.registry.files.read_bytes(NAME)
    with pytest.raises((OSError, ValueError)):
        d.registry.files.snapshot("almanac")
    (out,) = d.execute("get", GET | {"id": NAME}, host=host())
    assert out.error == "Unavailable"
    assert str(root) not in str(out)


def test_the_guide_and_the_reader_are_optional_and_use_the_host_tool(root):
    """A host can opt into just the reader on a custom tool without a search service."""
    d = Dispatch([Tool("open", "Read.", writes=False)], skill_search="words")
    d.add("almanac", source(root))
    assert "package-file" not in d.registry.names()
    assert not d.registry.skills
    d.add("package-file", package_file_plugin("open"))
    assert not check.problems(d)
    assert d.registry.package("package-file").search is None
    assert set(d.registry.skills) == {GUIDE}
    assert "package-file/get" in d.skill(GUIDE)
    for question in d.registry.skills[GUIDE].answers:
        assert d.registry.best_skills(question)[0].name == GUIDE
    assert d.execute("open", GET | {"id": NAME}, host=host())[0].payload == BODY
    assert d.execute("search", QUERY, host=host())[0].error == "NotFound"
    with pytest.raises(ValueError, match="already"):
        d.add("package-file", package_file_plugin("open"))


def test_scope_is_private_filters_before_limits_and_cannot_publish(root):
    """Concurrent request views restrict names before ranking and cannot export snapshots."""
    seen = []
    second = "other/reference/seasons.md"

    def find(call, *, q, names, limit):
        assert call == "caller" and q == "solstice" and limit == 1
        seen.append(names)
        return [hit(name) for name in sorted(names)[:limit]]

    d = assemble(root, find)
    d.add("other", source(root))

    def run(allowed):
        def visible(tool, path):
            return "/files/" not in path or path.startswith(allowed + "/")

        view = scoped(d.registry, visible)
        with pytest.raises(PermissionError):
            view.files.snapshot("almanac")
        assert len(view.files.names()) == 3
        (out,) = d.execute("search", QUERY | {"limit": 1}, host=host(visible))
        return out.payload

    with ThreadPoolExecutor(2) as pool:
        a, b = pool.map(run, ["almanac", "other"])
    assert NAME in a and second not in a
    assert second in b and NAME not in b
    assert {frozenset([NAME]), frozenset([second])} == set(seen)
    assert len(seen) == 2


def test_hidden_and_absent_files_are_indistinguishable(root):
    """Neither a lookup nor the search callback can reveal an inaccessible name."""
    d = assemble(root, lambda *a, **kw: pytest.fail("called"))
    private = host(lambda tool, path: "/files/" not in path)
    for name in (NAME, "none/absent", "almanac", "none"):
        (out,) = d.execute("get", GET | {"id": name}, host=private)
        assert out.error == "NotFound"
        assert "No such package file" in out.payload and name not in out.payload
    assert "almanac" not in d.execute("get", GET, host=private)[0].payload
    assert "No matching" in d.execute("search", QUERY, host=private)[0].payload
    for deny in ("package-file/get", "package-file/search"):
        restricted = host(lambda tool, path, deny=deny: path != deny)
        assert d.execute("search", QUERY, host=restricted)[0].error == "NotFound"


def test_scope_and_current_content_are_checked_again_on_provider_results(root):
    """Drop duplicates, unauthorized names and hits for outdated bytes."""

    def find(call, *, q, names, limit):
        assert names == {NAME}
        return [hit("other/hidden"), hit(text="obsolete"), hit(), hit()]

    d = assemble(root, find)
    d.add("other", source(root))
    assert not check.problems(d)
    (out,) = d.execute("search", QUERY | {"package": "almanac"}, host=host())
    assert out.payload.count(BODY) == 1
    assert "obsolete" not in out.payload and "hidden" not in out.payload
    (root / "reference/seasons.md").write_bytes(b"local edit")
    (out,) = d.execute("search", QUERY | {"package": "almanac"}, host=host())
    assert "No matching" in out.payload


def test_failures_have_safe_refusals_and_preserve_untyped_results(root):
    """Explicit failures reveal no private paths and unrelated searches still answer."""

    def fail(*a, **kw):
        raise RuntimeError("private path")

    d = assemble(root, fail)
    assert d.execute("search", QUERY, host=host())[0].error == "Unavailable"
    (out,) = d.execute("search", {"q": "list package files"}, host=host())
    assert GUIDE in out.payload and "incomplete" in out.payload
    assert "private" not in out.payload
    for wrong in ({"q": "  "}, {"limit": 0}, {"limit": True}, {"package": "../x"}):
        assert d.execute("search", QUERY | wrong, host=host())[0].error == "BadInput"
    for name in ("almanac/sample", "a//", "bad name"):
        assert d.execute("get", GET | {"id": name}, host=host())[0].error == "BadInput"


@pytest.mark.parametrize(
    ("tool", "request_args"),
    [
        ("get", GET),
        ("get", GET | {"id": NAME}),
        ("get", GET | {"id": "almanac/sample"}),
        ("get", GET | {"id": "unknown/file"}),
        ("search", QUERY),
        ("search", {"q": "solstice"}),
    ],
)
def test_direct_terminal_and_mcp_agree(root, tool, request_args, capsys, monkeypatch):
    """Compare the same read, refusal or search through all three transports."""
    d = assemble(root, lambda *a, **kw: [hit()])
    expected = d.execute(tool, request_args, host=host())
    monkeypatch.setitem(
        sys.modules, "_files_host", SimpleNamespace(dispatch=d, request=host)
    )
    monkeypatch.setattr(
        cli,
        "settings",
        lambda: {"host": "_files_host:dispatch", "request_host": "_files_host:request"},
    )
    code = cli.main(["call", tool, json.dumps(request_args)])
    captured = capsys.readouterr()
    (reply,) = results(d.server("files", host=lambda ctx: host()), (tool, request_args))
    assert reply.structuredContent == {"items": render(expected).items}
    assert (
        reply.content[0].text
        == captured.out.removesuffix("\n")
        == render(expected).text
    )
    assert code == int(reply.isError) == int(expected[0].status != "read")


def test_reader_registration_rejects_the_wrong_tool_and_name():
    """The reader needs its documented path and the host's read-only tool."""
    r = Registry()
    with pytest.raises(ValueError, match="read tool"):
        r.register("package-file", package_file_plugin("create"))
    with pytest.raises(ValueError, match="register package-file"):
        r.register("default", package_file_plugin("get"))


def test_guide_steps_use_only_available_operations_and_permitted_names(root):
    """Examples follow the caller's file visibility and search permissions."""
    d = assemble(root, lambda *a, **kw: [])
    request = {"path": "skill/get", "name": GUIDE}

    def guide(deny):
        return d.execute("get", request, host=host(lambda t, p: p != deny))[0]

    full = guide("none").payload
    assert NAME in full and "search {" in full
    assert "search {" not in guide("package-file/search").payload
    assert NAME not in guide("almanac/files/reference/seasons.md").payload
    assert guide("package-file/get").error == "NotFound"
    d = Dispatch()
    d.add("package-file", package_file_plugin("get"))
    assert guide("none").payload.endswith('get {"path": "package-file/get"}')
    assert "search {" not in guide("none").payload


def test_stale_or_removed_rows_cannot_supply_a_passage(root):
    """A removed file stays absent even when the index still has a passage for it."""

    class Rows(list):
        degraded = True

    d = assemble(root, lambda *a, **kw: Rows([hit()]))
    (root / "reference/seasons.md").unlink()
    answer = d.execute("search", QUERY, host=host())[0].payload
    assert "words only" in answer and NAME not in answer


def test_a_replacement_directory_and_a_moving_source_cannot_be_published(
    root, monkeypatch
):
    """The importer must see the same directory and selected bytes throughout the scan."""
    from mcp_dispatch._resources import Root

    d = assemble(root)
    read = Root.read

    def changing(self, name):
        text = read(self, name)
        (root / name).write_bytes(b"edited")
        return text

    monkeypatch.setattr(Root, "read", changing)
    with pytest.raises(OSError, match="changed"):
        d.registry.files.snapshot("almanac")
    root.rename(root.parent / "old")
    root.mkdir()
    with pytest.raises(OSError, match="directory changed"):
        d.registry.files.read_bytes(NAME)


def test_whole_directory_selection_and_empty_snapshots_are_explicit(root):
    """An explicit root selection covers nested files and an empty selector tuple selects nothing."""
    (root / "sample").unlink()
    r = Registry()
    r.register("a", source(root, ("",)))
    assert set(r.files.snapshot("a")) == set(r.files.names("a"))
    assert r.files.names("a", "ref") == r.files.names(prefix="a/ref")
    with pytest.raises(ValueError):
        r.files.names(prefix="../")
    with pytest.raises(ValueError):
        r.files.names("bad/name")
    assert r.files.names("absent") == ()


def test_file_only_and_skill_only_hosts_keep_separate_search_inputs(root):
    """A host can omit both built-in plugins and still use the Python directory."""
    d = Dispatch(builtin_skills=False)
    d.add("almanac", source(root))
    assert d.registry.files.read_text(NAME) == BODY
    assert d.registry.skills == {}
    assert d.registry.searchers() == []
    assert "package-file" not in d.registry.help("")


def test_relative_roots_follow_the_declaring_plugin_from_another_working_directory(
    root, monkeypatch
):
    """The module that owns the declaration wins over a decoy working directory."""
    from pathlib import Path
    from types import ModuleType

    module = ModuleType("installed_almanac")
    module.__file__ = str(root.parent / "client.py")
    monkeypatch.setitem(sys.modules, module.__name__, module)

    class Client(Plugin):
        __module__ = module.__name__
        package_files = PackageFiles(Path("files"), ("",))

    class Wrapper(Client):
        pass

    other = root.parent / "elsewhere"
    (other / "files" / "reference").mkdir(parents=True)
    (other / "files/reference/seasons.md").write_bytes(b"wrong directory")
    monkeypatch.chdir(other)
    d = Dispatch()
    d.add("almanac", Wrapper)
    assert d.registry.files.read_text(NAME) == BODY


def test_a_delegated_skill_shares_reading_and_keeps_one_set_of_index_inputs(
    root, monkeypatch
):
    """Reading files from a wrapper leaves skill identities, vectors and current bodies intact."""
    from mcp_dispatch import _skill_meaning

    skills = root.parent / "skills"
    skills.mkdir()
    path = skills / "calendar.md"
    header = "---\ntitle: Plan a calendar\nsummary: Find the season\nanswers: [When is summer?]\n---\n"
    path.write_text(header + "first body", encoding="utf-8")

    class Owner(Plugin):
        package_files = PackageFiles(root)

        @classmethod
        def skills_dir(cls):
            return skills

    class Wrapped(Owner):
        __module__ = "another_module"

        @classmethod
        def skills_dir(cls):
            return Owner.skills_dir()

    inputs = []

    def embed(texts):
        inputs.extend(texts)
        return [[1.0] for text in texts]

    monkeypatch.setattr(_skill_meaning, "_load", lambda: embed)
    d = Dispatch()
    d.add("almanac", Wrapped)
    assert not inputs
    assert d.best_skills("When is summer?")[0].name == "calendar"
    d.add("package-file", package_file_plugin("get", find=lambda *a, **kw: []))
    assert d.best_skills("When is summer?")[0].name == "calendar"
    path.write_text(header + "new body", encoding="utf-8")
    assert d.skill("calendar") == "new body"
    assert inputs.count("Plan a calendar") == inputs.count("Find the season") == 1
    assert all("calendar.md" not in name for name in d.registry.files.names())


@pytest.mark.parametrize(
    ("filename", "original"),
    [
        ("plain.txt", "  One\r\nTwo\n"),
        ("settings.toml", "# comment\n[site]\nname = 'München'\n"),
        ("defaults.json", '{ "format" : 1, "key" : null }\n'),
        ("header.md", "---\ntitle: My note\n---\nBody\n"),
    ],
)
def test_plain_files_are_served_verbatim_without_format_parsing(
    root, filename, original
):
    """Preserve line endings, whitespace and headers across text formats."""
    (root / filename).write_bytes(original.encode())
    d = assemble(root)
    (out,) = d.execute("get", GET | {"id": "almanac/" + filename}, host=host())
    assert out.status == "read" and out.payload == original
    assert render([out]).text == original


def test_transport_clipping_is_visible_and_leaves_the_source_intact(root):
    """Only the bounded display truncates a long multibyte payload."""
    original = "☀" * 10000
    (root / "large.txt").write_bytes(original.encode())
    d = assemble(root)
    (out,) = d.execute("get", GET | {"id": "almanac/large.txt"}, host=host())
    assert out.payload == original
    assert render([out]).text.endswith("…")
    assert len(render([out]).text.encode()) <= 24000
    assert d.registry.files.read_text("almanac/large.txt") == original


def test_package_file_cli_limit_coercion_next_prefix_and_guide_placeholder(root):
    """CLI string limit coerces cleanly, search hits use next:, and guide avoids solstice."""
    from mcp_dispatch import command

    d = assemble(root, lambda *a, **kw: [hit()])
    args = command.arguments(["q=solstice", "t=package-file", "limit=3"])
    text, ok = command.outcome(d.registry, "search", args, host=host())
    assert ok and 'next: get {"path": "package-file/get", "id":' in text

    (guide,) = d.execute(
        "get", {"path": "skill/get", "name": "find-package-files"}, host=host()
    )
    assert guide.status == "read"
    assert '"solstice"' not in str(guide.payload) and '"<words>"' in str(guide.payload)
