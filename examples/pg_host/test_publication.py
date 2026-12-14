"""Integration with a disposable database, client metadata and the real model."""

import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from mcp_dispatch_pg import Content, Runner
from mcp_dispatch_pg.derived import derive
from mcp_dispatch_pg.registry import link_type_put, type_put
from psycopg import sql
from psycopg.conninfo import make_conninfo

from mcp_dispatch import (
    Dispatch,
    Host,
    Outcome,
    PackageFiles,
    Plugin,
    package_file_plugin,
    searches,
)

from .publication import ACTOR, KIND, Release, digest, install, key, publish
from .retrieval import index_one, provider, targets

AM = "almanac"
OBS = "observatory"
SEASONS = "reference/seasons.md"
ARCHIVE = "reference/old.md"
S = f"{AM}/{SEASONS}"
A = f"{AM}/{ARCHIVE}"
T = "templates/calendar.json"
FIRST = "At the summer solstice our daylight lasts longest. Meridian marker A."
SECOND = "Solstice notes. Meridian marker B."
OLD = "Solstice archive. Lantern marker."
INITIAL = {SEASONS: FIRST, ARCHIVE: OLD, T: "solstice template"}


@pytest.fixture
def db():
    url = os.environ.get("PACKAGE_FILE_TEST_URL")
    if not url:
        pytest.skip("Set PACKAGE_FILE_TEST_URL to a disposable server with pgvector")
    name = "pf_" + uuid4().hex
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(
                sql.Identifier(name)
            )
        )
        try:
            address = make_conninfo(url, dbname=name)
            Runner().migrate(address)
            with psycopg.connect(address, autocommit=True) as db:
                type_put(db, slug="note", module="notes", code="nt")
                link_type_put(db, slug="cites")
                install(db)
                install(db)
                db.execute(
                    "INSERT INTO core.embedder(name,dim) VALUES ('bge-v1-chars900',768)"
                )
                for owner in (AM, OBS):
                    Content(db, actor=ACTOR).state(
                        None,
                        "package-file-acl." + key("main", owner),
                        {
                            "role": db.info.user,
                            "distribution": owner,
                            "model": Model.name,
                        },
                    )
                yield db
        finally:
            admin.execute(
                sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name))
            )


def stage(d, base, owner, version, files, indexed=("reference/",)):
    root = base / owner / "files"
    for path in root.rglob("*"):
        if path.is_file():
            path.unlink()
    for path, body in files.items():
        dest = root / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(body, encoding="utf-8")
    info = base / f"{owner}-fixture.dist-info"
    info.mkdir(exist_ok=True)
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.3\nName: {owner}\nVersion: {version}\n", encoding="utf-8"
    )

    class Client(Plugin):
        """Reference files."""

        package_files = PackageFiles(root, indexed)

    d.add(owner, Client)
    names = tuple(sorted(f"{owner}/{path}" for path in files))
    selected = {
        f"{owner}/{path}": text
        for path, text in files.items()
        if indexed and path.startswith("reference/")
    }
    return Release(owner, version, names, digest(selected))


class Model:
    name = "bge-v1-chars900"

    def __init__(self):
        from fastembed import TextEmbedding

        cache = os.getenv(
            "FASTEMBED_CACHE_PATH", str(Path.home() / ".cache/mcp-dispatch/fastembed")
        )
        self.embed = TextEmbedding(
            "BAAI/bge-base-en-v1.5", cache_dir=cache, threads=2, local_files_only=True
        )
        self.down = False

    def __call__(self, texts):
        if self.down:
            raise OSError("model offline")
        return [v.tolist() for v in self.embed.embed(texts)]


class Notes(Plugin):
    """Existing notes."""

    @searches(kinds=["note"])
    def search(self, call, *, q: str, limit: int = 5):
        rows = Content(call, actor=ACTOR).find(types="note", q=q, limit=limit)
        return "\n".join(row.text for row in rows)


def send(d, db, args, deny=None, tool="search"):
    host = Host(
        lambda tool, path: path != deny,
        lambda _: None,
        lambda b: Outcome("read", b.invoke(db)),
    )
    (reply,) = d.execute(tool, args, host=host)
    assert reply.status == "read", reply
    return reply.payload


def records(db):
    return {
        name: id
        for name, id in db.execute(
            "SELECT title,id FROM core.record WHERE type='package-file' AND retired_at IS NULL"
        )
    }


def pending(db):
    return db.execute(
        "SELECT COUNT(*) FROM core.work WHERE artifact='package-file-vector'"
    ).fetchone()[0]


def test_two_installed_packages_replace_withdraw_and_revive(db, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(tmp_path))
    model = Model()
    api = Content(db, actor=ACTOR)
    note = api.put("note", text="Solstice notebook")
    d = Dispatch(skill_search="words")
    d.add("note", Notes)
    d.add(KIND, package_file_plugin("get", find=provider("main", model)))
    first = stage(d, tmp_path, AM, "1.0.9", INITIAL)
    other = stage(d, tmp_path, OBS, "1.0.0", {SEASONS: "solstice observation"})
    assert not records(db)
    for name, release in ((AM, first), (OBS, other)):
        assert publish(db, d.registry, "main", name, release)
        assert not publish(db, d.registry, "main", name, release)
    ids = records(db)
    assert set(ids) == {S, A, f"{OBS}/{SEASONS}"}
    for path in (S, A):
        api.link(note.id, "cites", ids[path])
    assert pending(db) == 3
    q = {"q": "solstice"}
    narrow = q | {"t": KIND, "package": AM}
    assert "words only" in send(d, db, narrow)
    for _ in range(3):
        assert index_one(db, model)
    assert pending(db) == 0
    answer = send(d, db, q)
    assert all(t in answer for t in ("Solstice notebook", S, A, "observation"))
    assert "template" not in answer and "words only" not in answer
    two = send(d, db, narrow)
    assert S in two and A in two and OBS not in two and "notebook" not in two
    match = send(d, db, {"t": KIND, "q": "longest daylight of the year", "limit": 1})
    assert S in match and "Meridian marker A" in match
    hidden = send(d, db, narrow | {"limit": 1}, deny=f"{AM}/files/{SEASONS}")
    assert A in hidden and S not in hidden
    assert send(d, db, {"path": "package-file/get", "id": S}, tool="get") == FIRST
    model.down = True
    assert "words only" in send(d, db, narrow)
    model.down = False
    original = api.get(ids[S])[0]
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api.edit(ids[S], text="generic edit")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api.retire(ids[S])
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        derive(
            db,
            record=ids[S],
            actor=ACTOR,
            of_hash=original.hash,
            vector=[1.0] * 768,
            embedder=model.name,
            part="1",
        )
    assert api.get(ids[S])[0].hash == original.hash
    same = Dispatch()
    newer = stage(same, tmp_path, AM, "1.0.10", INITIAL)
    assert publish(db, same.registry, "main", AM, newer)
    assert pending(db) == 0 and records(db) == ids
    next_host = Dispatch(skill_search="words")
    next_host.add(KIND, package_file_plugin("get", find=provider("main", model)))
    updated = stage(next_host, tmp_path, AM, "1.1.0", {SEASONS: SECOND})
    assert publish(db, next_host.registry, "main", AM, updated)
    assert not publish(db, next_host.registry, "main", AM, updated)
    assert pending(db) == 1
    assert not api.vectors([ids[S], ids[A]])
    assert not derive(
        db,
        record=ids[S],
        actor=ACTOR,
        of_hash=original.hash,
        vector=[1.0] * 768,
        embedder=model.name,
        part="0",
    )
    assert index_one(db, model)
    assert records(db) == {path: id for path, id in ids.items() if path != A}
    assert api.get(ids[S])[0].text == SECOND
    assert api.get(ids[A], follow=False)[0].text is None
    assert api.get(note.id)[0].hash == note.hash
    assert {
        name: status for _, name, status in targets(db, "main", note.id, lambda n: True)
    } == {S: "live", A: "withdrawn"}
    assert targets(db, "main", note.id, lambda n: n == S) == [(ids[S], S, "live")]
    result = send(next_host, db, narrow)
    assert "Meridian marker B" in result and "Lantern" not in result
    revive = Dispatch()
    revived = stage(revive, tmp_path, AM, "1.2.0", INITIAL)
    publish(db, revive.registry, "main", AM, revived)
    assert records(db) == ids
    empty = Dispatch()
    clear = stage(empty, tmp_path, AM, "1.3.0", INITIAL, ())
    publish(db, empty.registry, "main", AM, clear)
    assert empty.registry.files.read_text(S) == FIRST
    assert records(db) == {f"{OBS}/{SEASONS}": ids[f"{OBS}/{SEASONS}"]}
    assert pending(db) == 0


def test_stale_untrusted_incomplete_and_aborted_publications_are_atomic(
    db, tmp_path, monkeypatch
):
    from dataclasses import replace

    monkeypatch.syspath_prepend(str(tmp_path))

    def attempt(version, files):
        d = Dispatch()
        release = stage(d, tmp_path, AM, version, files)
        return d.registry, release

    registry, first = attempt("1.0.10", INITIAL)
    publish(db, registry, "main", AM, first)
    api = Content(db, actor=ACTOR)
    marker = key("main", AM)

    def state():
        return (
            api.states(marker),
            records(db),
            pending(db),
            [(r.id, r.hash, r.text) for r in api.get(list(records(db).values()))],
        )

    before = state()
    for version in ("1.0.9", "1.0.10", "2.0.0-rc1"):
        registry, release = attempt(version, {SEASONS: SECOND})
        with pytest.raises(ValueError):
            publish(db, registry, "main", AM, release)
        assert state() == before
    registry, release = attempt("2.0.0", {SEASONS: SECOND})
    with pytest.raises(PermissionError):
        publish(db, registry, "private", AM, release)
    with pytest.raises(ValueError):
        publish(db, registry, "main", AM, replace(release, inventory=first.inventory))
    with pytest.raises(ValueError):
        publish(db, registry, "main", AM, replace(release, sha256=first.sha256))
    with pytest.raises(ValueError):
        publish(db, registry, "main", AM, first)
    (tmp_path / AM / "files" / SEASONS).write_bytes(b"\xff")
    with pytest.raises(UnicodeDecodeError):
        publish(db, registry, "main", AM, release)
    assert state() == before
    registry, release = attempt("2.0.0", {SEASONS: SECOND})
    with monkeypatch.context() as patch:

        def abort(*args, **kwargs):
            raise TimeoutError("lost publisher")

        patch.setattr(Content, "state", abort)
        with pytest.raises(TimeoutError):
            publish(db, registry, "main", AM, release)
    assert state() == before
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api.state(None, marker, None)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        api.put(KIND, title="untrusted")
    assert state() == before
    assert publish(db, registry, "main", AM, release)
    assert records(db) == {S: before[1][S]}


def test_concurrent_starts_recheck_the_high_water_mark(db, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from . import publication

    monkeypatch.syspath_prepend(str(tmp_path))
    start = Barrier(2)
    versions = {}

    def race(n):
        base = tmp_path / str(n)
        d = Dispatch()
        release = stage(d, base, AM, f"1.0.{n}", {SEASONS: str(n)})
        versions[n] = release
        with psycopg.connect(
            make_conninfo(db.info.dsn, password=db.info.password), autocommit=True
        ) as peer:
            start.wait(timeout=5)
            try:
                return publish(peer, d.registry, "main", AM, release)
            except ValueError as exc:
                assert "older release" in str(exc)
                return False

    # Each process has its own installed distribution and filesystem.
    from threading import local

    local_install = local()

    def process(n):
        from types import SimpleNamespace

        local_install.dist = SimpleNamespace(version=f"1.0.{n}")
        return race(n)

    monkeypatch.setattr(publication, "distribution", lambda name: local_install.dist)
    with ThreadPoolExecutor(2) as pool:
        assert list(pool.map(process, [9, 10]))[1]
    api = Content(db, actor=ACTOR)
    assert api.get(records(db)[S])[0].text == "10"
    scope = key("main", AM)
    assert api.states(scope)[scope]["sha256"] == versions[10].sha256
    assert pending(db) == 1


def test_a_claim_invalidated_during_embedding_cannot_complete(
    db, tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(tmp_path))
    d = Dispatch()
    original = stage(d, tmp_path, AM, "1.0.0", {SEASONS: FIRST})
    publish(db, d.registry, "main", AM, original)
    updated = Dispatch()
    release = stage(
        updated, tmp_path, AM, "1.1.0", {SEASONS: "winter " * 300 + "summer solstice"}
    )

    class LateModel:
        name = Model.name

        def __call__(self, texts):
            publish(db, updated.registry, "main", AM, release)
            return [[0.1] * 768]

    assert not index_one(db, LateModel())
    assert pending(db) == 1
    api = Content(db, actor=ACTOR)
    assert not api.vectors(records(db)[S])
    model = Model()
    assert index_one(db, model)
    vectors = api.vectors(records(db)[S])
    assert len(vectors) == 3 and all(v.current for v in vectors)
    updated.add(KIND, package_file_plugin("get", find=provider("main", model)))
    result = send(updated, db, {"t": KIND, "q": "summer solstice"})
    assert result.count("package-file " + S) == 1
    assert "solstice" in result
