"""Use the host's queue, existing vectors and ordinary Content search."""

from datetime import UTC, datetime, timedelta
from math import sumprod
from uuid import uuid4

from mcp_dispatch_pg import Content
from mcp_dispatch_pg.derived import derive
from mcp_dispatch_pg.pool import Holder
from mcp_dispatch_pg.work import work_claim, work_done, work_fail

from mcp_dispatch import PackageFileHit

from .publication import ACTOR, JOB, KIND, key


def passages(text):
    """Stable character offsets. The embedder name includes this segmenter version."""
    return {str(i): text[i : i + 1000] for i in range(0, len(text), 900)} or {"0": ""}


def index_one(db, model):
    """Claim before inference. A failed or invalidated claim cannot write vectors."""
    if not db.autocommit or db.info.transaction_status:
        raise ValueError("Use an idle, dedicated autocommit connection")
    holder = Holder("package-file", uuid4().hex, uuid4().hex)
    with db.transaction():
        jobs = work_claim(db, JOB, holder, 1, timedelta(minutes=5))
    if not jobs:
        return False
    record = jobs[0].record
    try:
        rows = Content(db, actor=ACTOR).get(record)
        if rows and rows[0].retired_at is None and rows[0].type == KIND:
            row = rows[0]
            parts = passages(row.text)
            name = model.name
            vectors = model(list(parts.values()))
            with db.transaction():
                if name != model.name:
                    raise ValueError("The embedding model changed")
                db.execute(
                    "SELECT id FROM core.record WHERE id = %s FOR SHARE", (record,)
                )
                db.execute(
                    "SELECT set_config('package_files.scope', %s, true)",
                    (row.data["scope"],),
                )
                if not work_done(db, record, JOB, holder):
                    return False
                for part, vector in zip(parts, vectors, strict=True):
                    if not derive(
                        db,
                        record=record,
                        actor=ACTOR,
                        of_hash=row.hash,
                        vector=vector,
                        part=part,
                        embedder=name,
                    ):
                        raise ValueError("Obsolete package file job")
        else:
            work_done(db, record, JOB, holder)
    except Exception:
        work_fail(
            db,
            record,
            JOB,
            holder,
            "indexing failed",
            datetime.now(UTC) + timedelta(minutes=1),
        )
        raise
    return True


class Matches(list[PackageFileHit]):
    """The host can tell the reader when only word results are available."""

    degraded = False


class _Query:
    def __init__(self, model, text):
        self.name = model.name
        (self.vector,) = model([text])

    def __call__(self, texts):
        return [self.vector]


def _excerpt(row, query, vectors):
    if row.snippet:
        return row.snippet
    parts = passages(row.text)
    if query and len(parts) > 1:
        scores = {
            v.part: sumprod(query.vector, v.values)
            for v in vectors
            if v.record == row.id and v.current and v.part in parts
        }
        if scores:
            return parts[max(scores, key=scores.get)]
    return parts["0"]


def _rank(db, ids, q, limit, model):
    results = Matches()
    if not ids:
        return results
    api = Content(db, actor=ACTOR)
    stored = api.vectors(ids, embedder=model.name, values=False) if model else []
    query = None
    if {v.record for v in stored if v.current} == set(ids):
        try:
            query = _Query(model, q)
        except Exception:
            pass
    results.degraded = query is None
    finder = Content(db, actor=ACTOR, embed=query)
    rows = finder.find(types=KIND, q=q, among=ids, limit=limit)
    long_ids = [r.id for r in rows if not r.snippet and len(r.text) > 900]
    vectors = api.vectors(long_ids, embedder=query.name) if query and long_ids else []
    for row in rows:
        results.append(
            PackageFileHit(row.title, row.data["sha256"], _excerpt(row, query, vectors))
        )
    return results


def provider(collection, model):
    """Bind to the same collection and embedder used by the rest of the host."""

    def find(call, *, q, names, limit):
        scopes = sorted({key(collection, n.partition("/")[0]) for n in names})
        with call.transaction():
            for scope in scopes:
                call.execute(
                    "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))",
                    (scope,),
                )
            ids = call.execute(
                """SELECT id FROM core.record WHERE type = %s AND retired_at IS NULL
                   AND data->>'scope' = ANY(%s) AND title = ANY(%s)""",
                (KIND, scopes, list(names)),
            ).fetchall()
            return _rank(call, [id for (id,) in ids], q, limit, model)

    return find


def targets(db, collection, source, allowed):
    """Resolve file targets of an authorized source, including withdrawn names."""
    rows = db.execute(
        """SELECT r.id, r.title, r.retired_at IS NOT NULL, r.data->>'scope'
           FROM core.link l JOIN core.record r ON r.id=l.dst
           WHERE l.src=%s AND r.type=%s ORDER BY r.id""",
        (source, KIND),
    ).fetchall()
    return [
        (id, name, "withdrawn" if gone else "live")
        for id, name, gone, scope in rows
        if scope == key(collection, name.partition("/")[0]) and allowed(name)
    ]
