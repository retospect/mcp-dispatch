"""Startup publication on an independent, trusted deployment connection."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path

from mcp_dispatch_pg import Content
from mcp_dispatch_pg.registry import type_put

from mcp_dispatch import Registry

KIND = "package-file"
JOB = "package-file-vector"
ACTOR = "package-publisher"


def install(db):
    """Run in the host migration, before exposing package files to requests."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended('core.registry', 0))")
        row = db.execute(
            "SELECT code FROM core.type WHERE slug = %s", (KIND,)
        ).fetchone()
        if row and row[0] != "pf":
            raise ValueError("Check the existing package-file type code")
        type_put(db, slug=KIND, code="pf", module=KIND, derive=[JOB])
        db.execute(
            "INSERT INTO core.actor (slug) VALUES (%s) ON CONFLICT DO NOTHING", (ACTOR,)
        )
        db.execute(Path(__file__).with_name("protect.sql").read_text(encoding="utf-8"))


def key(collection: str, package: str) -> str:
    if not all(re.fullmatch("[a-z][a-z0-9_-]*", v) for v in (collection, package)):
        raise ValueError("Use simple collection and owner names")
    return f"{KIND}.{collection}.{package}"


def digest(files: Mapping[str, str]) -> str:
    result = hashlib.sha256()
    for name in sorted(files):
        for value in (name, files[name]):
            raw = value.encode("utf-8")
            result.update(len(raw).to_bytes(8, "big"))
            result.update(raw)
    return result.hexdigest()


@dataclass(frozen=True)
class Release:
    """From the trusted build manifest, never from a tool argument."""

    distribution: str
    version: str
    inventory: tuple[str, ...]
    sha256: str

    def generation(self):
        if not re.fullmatch(r"(0|[1-9]\d*)(\.(0|[1-9]\d*)){2}", self.version, re.ASCII):
            raise ValueError("Use a final major.minor.patch release")
        return tuple(map(int, self.version.split(".")))


def _authorize(db, scope, release):
    grant = db.execute(
        """SELECT value->>'distribution' FROM core.state WHERE record IS NULL
           AND key = %s AND value->>'role' = current_user FOR SHARE""",
        ("package-file-acl." + scope,),
    ).fetchone()
    if not grant or grant[0] != release.distribution:
        raise PermissionError("No publication grant for this source")


def _stage(registry, package, release):
    if registry.files.names(package) != release.inventory:
        raise ValueError("Check missing or unexpected wheel resources")
    files = registry.files.snapshot(package)
    if digest(files) != release.sha256:
        raise ValueError("Install the verified package files")
    return files


def _apply(db, api, scope, release, files):
    rows = db.execute(
        """SELECT title, id, retired_at IS NOT NULL, data->>'sha256'
           FROM core.record WHERE type = %s AND data->>'scope' = %s FOR UPDATE""",
        (KIND, scope),
    ).fetchall()
    prior = {name: (id, retired, sha) for name, id, retired, sha in rows}
    for name, (id, retired, _) in prior.items():
        if name not in files and not retired:
            api.edit(id, text=None, data={"sha256": None, "distribution": None})
            api.retire(id)
    for name, text in files.items():
        sha = hashlib.sha256(text.encode()).hexdigest()
        data = {"scope": scope, "sha256": sha, "distribution": release.distribution}
        if name not in prior:
            api.put(KIND, title=name, text=text, data=data)
            continue
        id, retired, old = prior[name]
        if retired:
            api.restore(id)
        if retired or old != sha:
            api.edit(id, text=text, data=data)


def publish(db, registry: Registry, collection: str, package: str, release: Release):
    """Check one assigned installed distribution. Return whether the marker advanced."""
    scope = key(collection, package)
    generation = release.generation()
    if not db.autocommit or db.info.transaction_status:
        raise ValueError("Use an idle, dedicated autocommit connection")
    if distribution(release.distribution).version != release.version:
        raise ValueError("Refuse an unverified installed version")
    with db.transaction():
        _authorize(db, scope, release)
    files = _stage(registry, package, release)
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (scope,))
        _authorize(db, scope, release)
        api = Content(db, actor=ACTOR)
        prior = api.states(scope).get(scope)
        if prior:
            seen = tuple(prior["generation"])
            if prior["distribution"] != release.distribution or generation < seen:
                raise ValueError("Refuse a different source or older release")
            if generation == seen:
                if prior["sha256"] != release.sha256:
                    raise ValueError("Changed files require a newer release")
                return False
        db.execute("SELECT set_config('package_files.scope', %s, true)", (scope,))
        if not prior or release.sha256 != prior["sha256"]:
            _apply(db, api, scope, release, files)
        _stage(registry, package, release)
        _authorize(db, scope, release)
        api.state(
            None,
            scope,
            {
                "generation": list(generation),
                "sha256": release.sha256,
                "distribution": release.distribution,
            },
        )
    return True
