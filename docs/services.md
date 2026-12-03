# Services for plugins

One specification for what was discussed with Reto on 29 Nov 2026: what a plugin may need beyond its own code, how a host provides it, and what changes in Reticula. Of it, part 8 and the first step of part 5, the store in memory, are built in this library, on the branch `one-source` (see the end of part 8, and "Built" in part 5); nothing else is. It replaces `docs/secret-store.md` of the same day, whose content is part 3 here, changed where Reto ruled. Part 8 and the first half of part 5 were added on 1 Dec 2026, after a review of how Reticula uses the library; what was tried and measured for them was run that day on Reto's laptop against 0.2.0, with scripts that were not kept.

Read for it, as source: this library; Reticula (`db/pool.py`, `db/migrate.py`, `keystore.py`, `host.py`, the search lane, migrations 0002, 0003, 0302, `docs/format.md`); precis-mcp (`secrets.py`, `secret_status.py`, `users.py`, `kind_gate.py`, `cli/secret.py`, migrations 0059, 0111, 0239, 0248, 0285, `docs/reference/schema.md`); precis-static (`README.md`, "What stayed"). Nothing was run against a live precis. What is marked "tried" or "measured" was run on 29 Nov 2026 in a throwaway Postgres 17.12 (the image `pgvector/pgvector:pg17`) on Reto's laptop; `docs/services-tried.sql` is what was run, with what each step gave, and runs again in about two minutes.

## The parts

```
plugin                      declares what it needs; calls the handles it is given
mcp-dispatch                the tools; needs and providers; "not set up here"; a hit's call      (part 1)
                            the function as the action, read by reflection; nothing generated    (part 8)
                            the one search, and its store in memory                              (part 5)
mcp-dispatch-postgres       one database: a schema and migrations for each module                (part 2)
  secrets and settings      tokens, salts, configuration                                         (part 3)
  things and links          one row for each thing of any kind, and links between them           (part 4)
  index                     the store in Postgres behind the one search: embed, search           (part 5)
host                        says which services it provides, and adapts them to its accounts     (part 6: Reticula)
```

- Each service is a package of its own, with its own dependencies and its own tables. mcp-dispatch gets the mechanism and none of the services. Reto, asked whether mcp-dispatch gets the lot: the answer given was "each is a package", not objected to.
- A plugin depends on mcp-dispatch and on the services it uses. A host installs the ones it wants. A host with a vault or a search of its own (precis) provides those behind the same handles, and a plugin runs on either unchanged.
- The package names are working names. None is on PyPI (looked up on 29 Nov 2026: `mcp-dispatch-postgres`, `-secrets`, `-config`, `-things`, `-index`).

Why these services: precis-static says what kept a kind out of it, "a key, the network, a cache", reading the database, storing what it computes. Named here and not specified: outbound calls (backoff, limits for each provider, a guard on addresses an assistant supplied; precis `with_backoff`, `safe_fetch`), a cache of fetched answers, jobs that run after the call returns, files and images. Each would be a further service of the same shape. The index has a queue of its own until there are jobs.

Not services, and the host's as before: who is calling, who may read, the record of calls, limits and costs.

## 0. The tools stay what they are

The standard tools are what mcp-dispatch provides and what modules are written for: `get`, `search`, `create`, `destroy`, `share`. They are a list of `Tool`, each a name with properties (`description`, `writes`, `destructive`); a host may hand `Dispatch` a list of its own.

Why this many. The README has both reasons apart ("a small first read", "one switch per risk"); they are to stand together, as the reason for the number, there and in both guides:

- **Fewer tools, less to read.** Each tool's name, description and schema is read in every conversation before the first call.
- **Too few tools, no way to grant access by risk.** A client gives its permission tool by tool. With one tool for everything, "may read without asking" is also "may delete without asking". So there is one tool for each kind of risk: reading, finding, writing, removing for good, giving access.

What follows for the services:

- **A service adds no tool.** What it offers an assistant goes through these: the index answers `search`; a link is written through `create`. What it offers the operator is a command, not a tool.
- **A service acts on a tool's properties, never on its name.** It opens a transaction that only reads when `writes` is false, and so works on a host with a list of its own. A plugin is tagged with a tool's name, as today.

## 1. The mechanism, in mcp-dispatch

mcp-dispatch learns three words and knows no service.

**A need** is what a plugin declares. Any object with two attributes: `service`, the name of the service it asks for, and `optional`. Each service package defines its own (`Secret`, `Setting`, `Tables`, `Things`, `Indexed`).

```python
class Shelf(Plugin):
    """Books on a shelf: what is there and who has borrowed one."""

    needs = (
        Secret("api-key", "The key of the book service; https://books.example/account/keys gives one."),
        Tables("shelf"),
        Things("book"),
        Indexed("book"),
    )
```

**A provider** is what a host registers, one for each service: `Dispatch(provides=[secrets, tables, things, index])`.

```python
class Provider(Protocol):
    service: str                                                    # "secrets"
    def bind(self, package: str, needs: Sequence[Need]) -> object   # the handle; ValueError for a declaration it cannot accept
    def missing(self, package: str, needs: Sequence[Need]) -> str | None   # why the package cannot run now
    def status(self, package: str, needs: Sequence[Need]) -> list[str]     # lines for the operator
```

A provider may also have `redact(text) -> str`, applied where text leaves for the client, and `register(sub)`, which adds its commands under `mcp-dispatch <service> ...`, as a lane of Reticula adds its commands today.

**A handle** is what `bind` returns. The registry puts it on the plugin under the service's name: `self.secrets`, `self.things`. A handle whose work belongs to one call takes `call` as its first argument and never looks inside: the host told the provider how to get a connection and a caller out of it (part 6). So a plugin stays independent of the host, as precis-static's rule asks.

What the registry does with them:

- **At the start**: `bind` for each package and service. A declaration the provider refuses stops the start, as a broken plugin does. Changed by part 8: a package is loaded at its first use, so `bind` runs then, and `mcp-dispatch status` runs it for every package when the host is deployed.
- **Before an action runs**: `missing` for each service the package needs. The first reason refuses the call:

  ```
  [error:Unavailable] shelf is not set up on this server: its secret shelf/api-key is not set
  hint: no call sets it, and you cannot: tell the person that the operator of this server has to set shelf/api-key
  ```

  Help still answers, with a first line that says the same. In a search that names no kind the package is left out, with one line. The look is made for each call, so a package comes back without a restart. A host logs one line for each such package when it starts, and `Dispatch.unavailable()` returns them.
- **A service the host does not provide**: a package that needs it answers `this server has no <service>`, unless every need of that service is optional; the handle is then one that refuses each use.
- **`mcp-dispatch status`**: every package, every need, the provider's lines. It returns 1 when a package is not set up, for a deployment to run before the server starts.

Ruled by Reto, 29 Nov, on a missing secret making a package answer "not set up here" where a broken plugin stops the host: "great". precis-static already answers `Unavailable` for a library that is not installed.

**A hit's call.** A search hit and the end of a link are both `(package, kind, reference)`. To turn one into the call that opens it, an action says which kinds it opens: `@action(GET, opens=["book"])`, with one required argument, the reference. `registry.call_for(package, kind, reference)` returns the call as it is sent, `get {"path": "shelf/get", "id": "b12"}`, or nothing when the package is not installed or opens no such kind. Today `kinds=` is shown in help and checked by nobody.

The two texts above and the line in help are read by an assistant; by this library's rule they are tried with assistants before they ship, for one thing: that the assistant tells the person and does not try other calls.

## 2. One database: `mcp-dispatch-postgres`

Everything with tables sits on this. It owns the connection, the schemas and the migrations, and nothing else. It is lifted out of Reticula's `db/pool.py` and `db/migrate.py` (105 and 178 lines).

Postgres only. Reto: "I kinda maybe am happy with postgres as backend". No interface for other databases: one with a single implementation behind it would be a guess. MySQL commits each change of a table on its own, so "one migration file, one transaction" would not hold there; that was not run.

No ORM. psycopg and plain SQL, with migrations as files, as Reticula and precis have it. acatome-store uses SQLAlchemy for tables that run on SQLite, Postgres and MySQL; its vector search is then a second store (ChromaDB, or pgvector), and a change of its tables is `reingest --drop`, which secrets and links cannot do. What is relied on here is Postgres's own: a schema for each module, changes of tables that roll back, pgvector, and "who may read" joined into every search. If a host without Postgres is ever wanted, it gets another provider behind the same handle. Ruled by Reto, 29 Nov: "ok sold. No SQLAlchemy ORM."

**A schema for each module.** A service or a plugin with tables has one schema, named as the package with `-` written `_`. `pg_` at the front is refused by Postgres; two packages that come to one name are refused at the start. A plugin states the schema its SQL is written for, `Tables("shelf")`, and is refused under another name. SQL names its tables in full (`shelf.book`), in migrations and in actions. The search path of a call's connection is never changed: the host's own SQL runs on it. Reticula's tables stay in `public`.

Tried: two modules with a table of the same name; a foreign key from one schema into another; `pg_dump -n` for one module; `DROP SCHEMA ... CASCADE`, which took the other module's foreign key and left its rows; the type `vector` is not found unless `public` is on the search path.

**A role for each module is left out of the first cut.** Tried: under `SET LOCAL ROLE` a module could neither read nor create in another's schema (`permission denied for schema other`), and the same session took the role off again with `RESET ROLE`. So it stops a mistake and nothing else, and it brings grants that can be forgotten.

**Migrations for each module.** Files `migrations/NNNN_name.sql` beside the module, as `skills/` is, numbered from 0001 in each module. The ledger is one table, `mcp_dispatch.migration (module, version, name, checksum, applied_at)`; precis keys its own the same way (`_migrations`: version, plugin). The rules are those of Reticula's runner: one transaction for each file; a file that was applied and has changed is refused; a row without a file means a newer version has used the database, and is refused; one runner at a time; running twice applies nothing. A module names the modules that come before it (`things` before `index`). Tried: a table made and a column added inside a transaction that rolled back were gone.

Reticula's number ranges for its lanes need a coordinator and cannot serve a plugin from outside. They stay for what exists; a new module has a schema and numbers of its own.

**Two kinds of connection.**

- `conn(call)`: the connection of the call. What is written through it commits or rolls back with the call: a thing, a link, a request to index.
- `own()`: a short connection that commits at once. For what must not roll back with a call: a salt that was minted while something was already hashed with it; and for secrets, whose reading must not depend on a transaction that may be in a failed state.

**Checks**, under `mcp-dispatch tables check`: every foreign key has an index on the side that points (measured below: without it a delete was 65 times slower on 3,000,000 links); every file of every module is applied.

**Removing a module**: `mcp-dispatch tables drop <module>` withdraws its things first (part 4), then drops the schema. It asks for the name again.

## 3. Secrets and settings

One package, one schema, two tables that differ in one thing.

| | Secret | Setting |
|---|---|---|
| Stored | sealed with the key file | plain text |
| Shown by `status` | set or missing, a hint, when it changed | the value |
| In a dump | not readable without the key | readable |
| Scrubbed from answers | yes | no |

The rule between them: what would hurt when a dump leaks is a secret.

Both have a name `<package>/<key>`. The key is one or more parts joined by `/`; a part is lower case, `a-z 0-9 . _ -`, and starts with a letter or a digit; at most 200 characters in all. The package `host` is the host's own, and the registry refuses a plugin of that name. A value is text, not empty, at most 64 kB, and does not end in a newline.

```python
needs = (
    Secret("api-key", "The key of the book service; https://books.example/account/keys gives one."),
    Secret("link-salt", "Signs the links it sends out.", mint=True),
    Secret("account/*/token", "What a person's own account at the book service gave.", optional=True),
    Setting("region", "Which of the service's regions to ask.", default="eu"),
)
```

- `about` is one line for the operator: what it is for and where to get one. It is never shown to an assistant.
- `mint=True`: nobody sets it. 32 random bytes as URL-safe base64, made the first time it is read, and it stays. This is the salt, the pepper, the key for signed links. Two processes that mint at once both end with the stored one (`INSERT ... ON CONFLICT DO NOTHING`, then read back; precis, migration 0248: a pepper that was overwritten kills every hash made with it).
- `*` stands for one part, for a secret that exists once for each account. Such a declaration is optional or minted.
- A key that fits no declaration is refused when it is used: the declarations are the list of what the code reads. precis keeps such a list and a test that fails when the code reads a name outside it.

`self.secrets`: `get(key)`, `has(key)`, `set(key, value)`, `delete(key)`, `names()`. `self.settings`: `get(key)`, which returns the default when nothing is set, and `set(key, value)`. A package cannot name another's. A secret that is not set raises `SecretMissing`, a `DispatchError` with the code `Unavailable`.

**Sealed in the process.** The key is 32 random bytes as base64 in a file. From it: the cipher key, HKDF-SHA256 with the info `mcp-dispatch secrets v1`, for AES-256-GCM; and a key id, the first four bytes of SHA-256 over `mcp-dispatch secret key id v1` and the key. A stored value is `0x01`, the key id, a nonce of 12 bytes, the ciphertext and its tag. The associated data is `mcp-dispatch-secret-v1` and the name, so a value copied to another name does not open, and a wrong key is noticed by its id before anything is decrypted. This is the form of Reticula's `keystore.py`, which has been through a rotation and a restore. precis encrypts in the database with a passphrase that is a row of the same database: it is in every physical backup, and each value crosses to the server in plain text. Here a dump of any kind holds sealed values only.

**The key is named by its path, never given as a value**: `--key-file <path>` or a setting of the host. Not `--key "$(cat <file>)"`: tried on macOS, `ps -ww -o args=` printed the value. Ruled by Reto, 29 Nov: "Good call. That is clean." The file is closed to the group and to others and is refused otherwise. There is no default path.

**What keeps a secret from the assistant.**

1. Nothing leads to the store: no tool, no action, no skill, and `mcp-dispatch call` as little as a client.
2. Answers are scrubbed. Every secret this process has read, set or minted, of eight characters or more, is replaced by `[secret shelf/api-key]` where text leaves for the client (`_caller` in `mcp_tools.py`, `command.outcome`), and a warning names the action and the secret. A shorter value cannot be scrubbed without damaging ordinary text; `status` marks it.
3. An exception that is not a `DispatchError` is the host's to answer. A host that lets one reach the SDK passes its message through `redact` first.
4. No command prints a secret, and a value is never an argument of a command: standard input, or a prompt without echo. Ruled by Reto, 29 Nov, on no command printing one: "ok".

**Changes reach a running process within a minute.** Each value is kept in the memory of the process with its version; one `SELECT name, version` serves every name for 60 seconds; a name that was not found is never remembered. A forked child starts empty.

**A record.** `set`, `mint`, `delete` and `rekey` write a row. `read` writes one each time a process decrypts a value, which is at its first use and after each change. The row names host, user, pid and the first four words of the command line, with anything that looks like a credential taken out. The process says this about itself: evidence, not proof.

**Commands**: `mcp-dispatch secrets set <name>`, `mint <name>`, `delete <name>`, `rekey --new-key-file <path>` (every value sealed again, one transaction, the server stopped), and the same `set` and `delete` for settings. The hint of a secret: 24 characters or more show the first three and the last two; a shorter one may be a person's password and shows its length only.

**For a plugin's tests** the package has both stores in memory, so that a plugin's tests need no database.

**For the guide of plugin authors**: read a secret where it is used and keep it nowhere; send it only to the service it is for, at an address fixed in the code; never put it, or the text of an HTTP library's exception, into an answer or a log; a child process gets it on standard input; no action takes one as an argument, since an argument has passed through the assistant.

**What it does not protect against.**

- A plugin against another plugin, or against the host. A plugin runs as the server, which has to read the key file, and the key is in the memory of the process the plugin runs in. Only a plugin in a process of its own under another user would be kept out, and this design has none. Install plugins that are trusted, pinned by hash.
- Anything with a shell as the server's user.
- A secret in another form in an answer: encoded, or in pieces.
- A plugin that sends its token where an argument tells it to.
- A read that leaves no row: who has the database and the key can read without the store.
- A lost key file: the secrets are gone with it. It needs a backup of its own, and a restore needs the key that was in use when the dump was taken.
- A host without a database has no secrets and no settings. A provider that keeps them in files can be written later without a change to any plugin.

## 4. Things and links

One row for each thing that can be linked to or found, whatever package it belongs to. precis has it as `refs`, Reticula as `node`.

```sql
CREATE TABLE things.thing (
    id          bigserial PRIMARY KEY,
    package     text NOT NULL,
    kind        text NOT NULL,
    ref         text NOT NULL,
    title       text NOT NULL,
    owner       text,                    -- the host's word for who it belongs to; not read here
    withdrawn_at timestamptz,
    UNIQUE (package, kind, ref)
);
CREATE TABLE things.link (
    src         bigint NOT NULL REFERENCES things.thing (id) ON DELETE CASCADE,
    rel         text NOT NULL,
    dst_package text NOT NULL, dst_kind text NOT NULL, dst_ref text NOT NULL,
    dst         bigint REFERENCES things.thing (id) DEFERRABLE,
    PRIMARY KEY (src, rel, dst_package, dst_kind, dst_ref)
);
CREATE INDEX ON things.link (dst);
```

- **The row is a stub.** A module keeps what is its own in its own tables, with a foreign key to the stub (`shelf.book.thing_id`). A link points at stubs. So a link is a real link of the database, between stubs, and no module's table is pointed at by another module.
- **The row stays narrow.** It is a contract with every module. precis's `refs` has grown columns that only papers use (`pdf_sha256`, `retraction_status`). What only one kind needs goes into that kind's table.
- **The title is there** so that a thing whose package is not installed can still be named.
- **The target of a link is always its name, and its row when the row is here.** This is Reticula's `link` (`dst_address`, and `dst_node_id` that may be empty); its readers match on either, so a target that arrives later is found without anything being filled in.

| The target | In the database | What is shown |
|---|---|---|
| is here | the row | the thing, and the call that opens it |
| is here, its package is not installed | the row | kind and title, and that the package is not installed here |
| is not here yet, or is on another instance | the name | the name |
| was withdrawn | the row, marked | "withdrawn" |

`self.things`: `put(call, kind, ref, title)`, `withdraw(call, kind, ref)`, `link(call, src, rel, dst)`, `unlink(...)`, `links(call, of, rel=None, hops=1)`. A module declares the kinds it stores: `Things("book")`.

**Integrity, tried**, with two modules: a link to a thing that is not there is refused; a module's row without its stub is refused; a thing that something links to cannot be deleted; deleting a thing takes its module row and its links out with it. Loading and not loading a module's code changes none of this: the constraints are in the database.

**What the database does not hold, and what is done about it.**

1. A stub with no module row behind it can be made. A module writes both in one transaction; `mcp-dispatch things check` finds the stubs that have none.
2. Dropping a module's schema leaves its stubs. Removing a module withdraws or deletes them first, in the same transaction, and is refused while other modules link to them.
3. Several things that link to each other cannot be deleted in one statement. Tried, both work: their links first, then the things; or the check put off to the commit, for which the constraint is `DEFERRABLE`.
4. A link to a thing outside this database cannot be checked by any database. Reto, on these limits: "I think the limitations are reasonable."

**Measured**, 1,000,000 things and 3,000,000 links:

| | |
|---|---|
| The links of one thing, in and out, with titles | 0.9 ms |
| Everything within two hops | 0.6 ms |
| A thing by its name, with its module row | 0.3 ms |
| Deleting a thing with its module row and three links | 1.2 ms |
| The same without the index on the target | 79 ms |
| 1,000 links written one after another | 10 ms |
| Loading 3,000,000 links | 20 s; 6 s without the foreign keys |
| Removing 100,000 things of a module | about 1.5 s |

**Who may read** is not decided here. The host gives the provider one function, `readable(call)`, which returns SQL for the ids the caller may read, and every reading here joins it. A host with one user returns nothing and everything is readable.

## 5. The index

**One search, two stores.** Changed on 1 Dec 2026; before, the search for skills stood apart from the index. Reto: "it is identical (with a magic tag) to skill search that we already offer", and on one interface with two stores: "good. Lets make it so."

The search for skills is an index of things already:

| The index | The search for skills today |
|---|---|
| `(package, kind, ref)` | the plugin's package, `skill`, the name of the file |
| pieces: several texts for one thing | the title, the summary and each line of `answers`, each embedded on its own |
| the score of a thing | that of its closest piece |
| a line of the text | the summary |
| the call that opens it | `get {"path": "skill/get", "name": "<name>"}` |

So there is one interface, the one below (`put`, `remove`, `search`), and two stores behind it. They differ in how long a thing lives and in who may read it, not in what a search is.

- **In memory, in mcp-dispatch.** The skill search of today, written for things of any kind, with `skill` as its first kind. For what a package ships in its wheel and everyone may read. It has no "who may read"; it belongs to one process and is built again in each, at the first search. Nothing is written beside it: no file of vectors, in a wheel or in a cache. Such a file would be a generated copy, bound to one model, with a check of its own for whether it is stale (part 8).
- **In Postgres, in the index package.** What the rest of this part says: for what is written while the host runs, with the host's `readable(call)` joined in, for several processes.

Measured on 1 Dec 2026 on Reto's laptop, with the model files on the machine: the model loads in 351 ms; the 37 texts of Reticula's six skills are embedded in 340 ms, 9 ms a text; one question in 8 ms; their vectors are 111 kB as 32-bit numbers. At that rate the 300 skills of a host like precis take about 17 s at the first search. That figure is reckoned, not measured. A host with the Postgres store can index what its packages ship when it is deployed, and pay it once.

**The first step** needs no service and no decision: the skill search becomes the store in memory behind this interface, and every answer of a search stays as it is, to the character. So no text changes and nothing is to be tried with assistants; the library's tests of the skill search say whether it holds.

**Built** on the branch `one-source` (1 Dec 2026), the first step and no more: `index.py`, the store in memory (`MemoryIndex`), which a registry has as `Registry.index`.

- `put(package, kind, ref, text, piece=0)`, `remove(package, kind, ref)` and `search(q, package=None, kind=None, limit=10)`, which returns the hits as they are listed below. The store takes the package by name and no call: the handle that binds a package and takes the call is part 1, and the store has no "who may read".
- A guide is a thing of its package, of the kind `skill`, with its file's name as `ref`; its pieces are its title, its summary and each line of `answers`. The guides are put when their package is registered and brought in step before each search for guides, since the registry holds them in a dict that a host or a test may add to. A piece is embedded at the first search that needs it, and again only when its text changes.
- What is the guides' own stays with them (`skills.py`): the bar beside other packages (above .62, within .10 of the best, two words, three at most), the line that says the model could not be used, and what an answer looks like.
- The store matches by meaning, or by words where it is set up for words or its model cannot be used, and a search says which (`Hits.by`). The rule for words is the one of the skill search, said for any thing: a word in the ref or the title counts three, in the line one, in the best matching of the other pieces two.

Taken by the builder, not ruled:

- **Piece 0 is the title and piece 1 the line a hit shows.** The store in Postgres reads what a thing is called from its stub (part 4); here there is none. It keeps `put` as it is specified, and the table above holds as it stands. The other way is a title and a line handed to `put`.
- **The bar below which a match is noise is the store's**, as the cut of a model is in Reticula's search lane. It is the .47 that was measured on guides, and it now holds for any kind that is put.
- **`closest(q, package=None, kind=None)`**: every thing with its closest piece and how close, with no bar applied. The test that measures the bars needs it, and so does a host that sets bars of its own.
- **Nothing is exported from the package and no guide names the store.** A plugin can reach it as `self.registry.index`; what may be put into it is open (point 17).

How it was proved: the tests of the skill search pass as they were, but for the one that measures the bars, which read the vectors through a class that is gone (`SkillVectors`). 4,480 answers were compared between the tree before and after, to the character: 280 searches (the 196 of `tests/data`, every title, summary and answer of its 13 guides, and a few of one word or none), each as a plain search, as a search for guides, with `limit` 2 and through `best_skills`, by meaning with the model and by words, alone and beside another package. None differs. Reticula's suite on this tree: 3,761 passed, 6 skipped, as before. The script that compared was not kept.

What is not decided is under "Ruled, and open": tags (14), where skills live on a host that has both stores (15), a thing that is deleted (16), what may be put into the store in memory (17), the model (18).

**The request.** `self.index.put(call, kind, ref, text, piece=0)`. It is queued and embedded later; a later request for the same `(package, kind, ref, piece)` replaces the earlier one. `remove(call, kind, ref)` takes all pieces. An indexed thing has a stub (part 4): the index holds text and vectors for it, and what it is called, who may read it and which call opens it come from the stub.

**Pieces.** A thing may have several texts, each with a vector of its own. A note has one. A long document has many, as precis's `chunks` are; Reticula has one text and one vector for each note today.

**The search.** `search(call, q, package=None, kind=None, limit=10)` returns hits `(package, kind, ref, piece, score, title, a line of the text)`, best first. Words, parts of words and vectors each rank, and the ranks are fused (reciprocal rank, as Reticula does it and precis before it). Each of them joins the host's `readable(call)`, so nothing the caller may not read is ranked or counted.

**What the assistant sees.** The package ships a plugin whose `@searches()` answers the `search` tool for every kind no other package names: one ranked list across packages, each hit with the call that opens it (`registry.call_for`). This is "one ranked list across packages" of `AGENTS.md`. A package with a search of its own for its kinds keeps it.

**Taken from Reticula's search lane**, which is this service with one binding, the table `node`. By its own description about a third of its 6,100 lines is general: the embedders (a deterministic one without dependencies, a real model that loads in the background, the cut for each model below which a match is noise, measured), the backlog and the worker (no write waits for a model; a search answers from words until the model is ready), one vector index for each model, the hybrid query, the fusion. The rest is Reticula's own: what is recent, groups, reading, rendering.

**It owns no truth.** The vectors can be rebuilt from the stored texts at any time; dropping them changes nothing else.

## 6. What changes in Reticula

1. **mcp-dispatch from PyPI.** 0.1.1 is there since 29 Nov 2026. `pyproject.toml` still takes the checkout beside it and says the library is not published: remove that table, set the requirement, lock, pin the release for the image, run `scripts/check-wheel` (`docs/open-0.6.0.md`, "Not switched to PyPI yet").
2. **Reticula provides.** `Dispatch(provides=[...])`, and the three functions the providers ask of a host: the connection of a call (`call.conn`), who a thing belongs to (`call.viewer`), and `readable(call)` from `permissions.readable_nodes_sql`. Its own transaction for each call stays as it is.
3. **The pool and the runner move** into `mcp-dispatch-postgres`. `db/pool.py` and `db/migrate.py` are frozen: this goes through the coordinator. Reticula's migrations keep their ledger and their numbers.
4. **Notes become things.** The graph lane writes a stub for each node in the transaction that writes the node (package `reticula`, the node's kind, its address as `ref`), so that a plugin's thing can link to a note and a note is found by the one search.
5. **The search lane is cut from `node`** in two steps. First inside Reticula: the lane reads stubs and pieces in place of `node`, with its relevance tests green; the cuts for each model were measured on notes, so this is the step that can go wrong. Then its general third is lifted into the index, as this library was lifted out of Reticula.
6. **Secrets.** No plugin of Reticula needs one today. `RETICULA_KEY_FILE` stays what it is.
7. **Trials.** The texts of part 1 are tried on Reticula's kit. A batch uses Reto's account and needs his word.

Not solved, and not in the first cut:

- **A note that links to a plugin's thing.** A note's links are part of its signed record and name a Reticula address (`docs/format.md`, frozen). A link from a plugin's thing to a note needs nothing. The other way needs either the thing to be a node, or a second form of address in the format.
- **A plugin's thing in a hub.** Membership is a signed record that names an atom. Until that is decided a plugin's thing is readable by its owner only.
- **Two copies of a note's text**, in `node` and in the index, while both exist.

## 7. The gripe box (proposed on 29 Nov, not ruled)

Reto: "a bug filer for the system so the agents can complain", "akin to the skill thing", though most would call it a plugin. Proposed: both, in two halves.

What exists: nothing in mcp-dispatch. Reticula has debug notes: a note of the kind `debug`, filed for the operator and readable by nobody else, the guide `report-a-problem`, the command `reticula-mcp debug-notes`, and no state. precis has the kind `gripe` with a whole loop of fixing on it. A plugin on a bare host has nowhere to complain.

- **The door is built in, as the package `skill` is**: one action through the tool that writes, one guide, on every host, no new tool. Because the complaints are as much about the dispatcher's own texts (help, errors, hints) as about a plugin, and are what comes back from use where a trial is what is asked before; because the dispatcher knows which package and version answered and which error it rendered, and attaches them; and because one wording on every host is tried once.
- **The store is a provider**, service `gripes`: Reticula writes a debug note as today, precis a gripe, another host a row. A host that provides none gets a line in its log, so the door never answers "not set up here".
- **A report carries** the package it is about, the assistant's text, the name of the model, the versions, and the caller's last calls where the host keeps a record of calls. Reticula keeps no sessions on the server; there the calls come from its own record or from the text, as its guide asks today.
- **Readable by the operator only**, scrubbed of secrets on the way in, and it stays on the instance: a report can hold a person's data, and sending it on to a plugin's author is the operator's to decide.
- **Not named in every error.** That costs context and invites noise. A guide found by the search, and perhaps one clause on an `Internal` error. When assistants file, and whether too readily, is for a trial.
- **State**: open or closed. More is the provider's own.

## 8. One source for each fact

Added on 1 Dec 2026, from a review of how Reticula uses the library. Reto: "this should be purely reflection, and DRY"; "We should not cache things that we can get. Ideally we generate nothing but the skill files."; "It should be tiny fast and trivial, just reflective magic." It breaks what is published, and may: "It's fine to be a breaking release."

What an assistant can be told about an action is on the function: its tag, its signature, its type hints, its docstring. Whatever else states the same is a copy. A copy needs a test that keeps it in step, and both go.

**The function is the action.** `def name(<what the host hands over>, *, <arguments>) -> str`, a plain function in a module, tagged (what may stand before the `*` is said near the end of this part). The tag sets one attribute and changes nothing else, so a test calls the function as the dispatcher does, with what the host hands to every call:

```python
# graph/handlers.py
@action(CREATE)
def link(call: Call, *, ref: str, to: str, rel: str = "part-of", remove: bool = False) -> str:
    """Connect two notes, or file a note under a hub. ..."""

# a test
assert "filed" in link(Call(conn, me), ref=note, to=hub)
```

A plugin class says what the package is for and names the modules its actions are in. The registry takes every tagged function those modules define. Proposed form, not ruled:

```python
class Reticula(Plugin):
    """Notes and hubs: the person's long-term memory, and the hubs they share."""

    modules = (content_handlers, graph_handlers, search_handlers)
```

There is one name for each argument, in the function and in the call: "that's the point, one name, dry and tidy" (Reto, on renaming Reticula's `query`, `kind` and `depth` to `q`, `t` and `hops` in its handlers and in every test that calls them). A fixed set of values is a `Literal` on the function, so help lists it and the dispatcher refuses anything else.

Tried on 1 Dec 2026 against 0.2.0, with scripts that were thrown away:

- A tagged function with `call` first, put on a plugin class as a static method, registers as it is. The action the registry holds is that same function. The check finds nothing wrong with it and its help page is printed.
- A value outside a `Literal` is refused through the dispatcher and passes in a direct call. mypy reads the direct call.
- Reticula's plugin made from its handlers by reflection (eight of its eleven published methods are a handler of the same name; the three short names and the two `Literal` types were mapped by hand) gave a contract equal to the pinned file and the same text for every help page.
- The tool of each action, read off its tag, is what Reticula keeps by hand in `calls.TOOLS`.

**What goes.**

| The copy | In its place |
|---|---|
| `skills/index.json` and `mcp-dispatch update` | The headers are read from the skill files. Measured with Reticula's six: the whole registry is built in 1.7 ms from the files and in 1.4 ms from the index. |
| The pinned contract (`--contract`, `contract` under `[tool.mcp-dispatch]`) | The tests that call the functions. What is lost: a default or a type that changes and that no test asserts. Taken as agreed, not ruled in so many words. |
| A host's methods that wrap its handlers | The handlers, tagged. |
| A host's table of the tool each action goes through | The tag, read when it is asked for. A look at an attribute of a function needs nothing kept. |
| A README's table of the tools and paths | A line that names the files where they are defined. Reto: "README.md can refer to the file where it is defined. No need to let it go stale." |

**What stays written by hand, and is checked.** Skills, the `Example:` of a docstring, and what a host tells a client first all name calls in prose. No reflection writes them. The check reads the calls in them and says which one no action accepts. Today it does that for docstrings and skills, and looks at the initial message for its length only: a host is to hand it its other texts (the initial message, the tools' descriptions, an instruction it ships).

**The tools' schemas stay as they are**: `path` and `calls`, and every other key let through. Made from the signatures they would change with every action. Measured for Reticula's eleven: all arguments of a tool's actions as one flat list add 27 to 873 characters a tool, 1,436 in all, and two arguments have one type in `put` and another in `edit`; a `oneOf` with one branch for each action adds 112 to 1,547, 2,676 in all. Not done, for Reto's reason: "minimal regeneration for all clients". An action that is added or changed alters nothing a client has listed. Whether every client passes keys the schema does not declare is not verified (Reticula's `docs/open-0.6.0.md`).

**Nothing is kept on disk, and a package is loaded when it is first used.**

- What the registry reads from a function it holds for the life of the process. The function cannot change while the process runs, so nothing can go stale, and nothing is written. Reto: "I feel we can cache the tools for reticula/? when we ask for it but it is not necessary."
- An entry point's name is the package. Its class is loaded, and its functions read, at the first call or help for a path of that package. "For a system like precis, we only use a tiny set of the functionality at one point, so, lazy loading seems fine."
- `?` loads every package: it prints a line for each. So does any other page of help, as it was built: a page names the skills that use an action and the kinds each package finds, and both are known only with every package loaded. A call for a path is what loads one package alone.
- A search will load none once the store answers it (part 5): a hit names its package, which is loaded when the hit is opened. Until then a search asks each package's own search and so loads them all.
- A package that cannot be loaded answers its first call with a refusal that says so. It no longer stops the host. This changes the rule "Fail loudly at the start" of `AGENTS.md`, and in part 1 the first point of "What the registry does": `bind` runs at the first use of a package, and `mcp-dispatch status` runs it for all of them when the host is deployed.

Measured on 1 Dec 2026 on Reto's laptop, Reticula's plugin on 0.2.0:

| | |
|---|---|
| The whole registry: eleven published methods read, six skills | 1.4 ms |
| One action read, the largest (`put`, eleven arguments) | 0.26 ms: signature and type hints 0.07, docstring 0.02, the pydantic adapters 0.09 |
| One call resolved against the registry | 0.0014 ms |
| One help page, made each time it is asked for | 0.34 ms |
| Importing Reticula's plugin into a new process | about 410 ms |

So what loading later saves is the import of a package, not the reading of its functions.

**The check walks as an assistant does.** `problems(dispatch)` asks for `?`, then `<package>/?` for each package, then `<package>/<action>?` for each action, and has every page made, beside what it checks today. Reto: "it will walk the tree automatically, check all the things." It runs at two moments:

- **When a package is released**, as one test: the library's helper, handed the plugin classes.
- **When a host is deployed**, on what is installed there: `mcp-dispatch check` and `mcp-dispatch status`, which return 1. This finds what no package's own release can: a dependency that is missing on that machine, two packages that were never installed together. "A broken package would be caught at deploy not at load, which is where we want it to be caught."

**What a plugin's tests are.** They call its functions and say what those do. How a call is resolved, repaired, answered with help or refused is tested in this library and not again in a plugin or a host. So is whether skills are found by the questions they answer: "the baseclass will validate recall in general, we don't need to do embedding tests in the children." One thing is then tested nowhere: two skills of one package that answer the same question. If it is wanted it is one more line of the check.

What a host still tests is its own: the transaction of a call, what is committed and rolled back, its record of calls, who may read.

**Built** on the branch `one-source` of this library on 1 Dec 2026, each step with its tests and the check clean (626 tests; 645 before, of which about 75 tested the index, the updater and the contract):

- the function as the action (`Plugin.modules`), handed what stands before its `*` by name; methods of the class are actions as before, since point 13 is open;
- skills read from their files; the index, `mcp-dispatch update` and `skills_from` gone;
- the pinned contract gone; a `contract` that is still named under `[tool.mcp-dispatch]` is refused with what to do, since a setting that was ignored would look as if it still pinned something;
- the walk, `check.integrity(plugins)` for a package's own tests, `problems(dispatch, texts=...)` for the calls a host names in texts of its own, and `run_problems`, which runs every shown call once;
- a plugin loaded at its first use; one that cannot be loaded answers `[error:Unavailable] <package> cannot be loaded on this server`, is logged, and fails the check.

Found on the way: an argument whose type has no JSON schema (a `Callable`) registered in 0.2.0, and help for its action then raised; the check stopped with a traceback. Such a type now stops the registration and is named.

Not done there: the plugin guide does not say that an action can be a function (point 13 first); the `Unavailable` refusal and the changed sentences of both guides are not tried with assistants (`AGENTS.md`, "Known and open"); over MCP a call is resolved on the event loop, so the first use of a plugin that is slow to import holds the other calls for that long, once.

**What changes in Reticula**, beside part 6:

1. The handlers take `call` and are the actions. `plugins/reticula` is the class and its line of modules.
2. `query`, `kind` and `depth` become `q`, `t` and `hops`, in the handlers and in every test that calls them.
3. The `Literal` types (`mode`, `preset`) and the docstrings an assistant reads move onto the handlers. Moved to the character they need no trial. `AGENTS.md` has each lane edit only its own files and has every text an assistant reads tried before it changes: with the docstrings in the lanes' files, that rule is to say that a handler's docstring is such a text.
4. `profile`, `rename` and `access` get a handler each. Today `rename` calls `profile(handle=...)` and `access` calls `share(person=None)`.
5. `calls.call("link", ...)` reads the tool off the tag. `calls.TOOLS` goes.
6. `tests/contract/`, `scripts/gen_contract.py`, `skills/index.json` and the tests that keep copies in step go. `tools.json` is asserted a second time, in Python, by the test that loads it.
7. The tests that are the library's go: JSON that is repaired, several calls in one, the search sent as a path, a skill found by each of its questions.
8. The README names the handler files in place of its table. `AGENTS.md` keeps a small selection.

**Done in Reticula** on its branch `one-source` (1 Dec 2026), against this library's branch: points 5, 6 and 8 of the list above. Its suite is green on it (3,756 passed, 6 skipped). Found on the way: a call that is named where a module is loaded cannot have its tool read off a tag, since the tag is on a function that is not there yet; three such constants became functions.

**What stands before the `*` is the host's** (ruled and built on 1 Dec 2026, after the above). Reticula's tests call a handler as `put(conn, me, text=...)` in 1,422 places in 69 files, and `def put(call, *, ...)` would have changed each. Reto: "this seems something that can be fixed with reflection? we need two forms or can we get away with one." One, and it is a rule about names:

- What stands after the `*` of a function is an argument of the call, as before.
- What stands before it is handed over by the host, by name. A parameter called `call` gets the call itself; any other gets what the call holds under that name.

An author writes the one definition that lists what the function needs, and a test calls it with just that:

| The author writes | A test calls | An assistant sends |
|---|---|---|
| `def put(call, *, text)` | `put(Call(conn, me), text="x")` | `create {"path": "reticula/put", "text": "x"}` |
| `def put(conn, viewer, *, text)` | `put(conn, me, text="x")` | the same |
| `def put(viewer, *, text)` | `put(me, text="x")` | the same |
| `def now(*, zone)` | `now(zone="UTC")` | `get {"path": "time/now", "zone": "UTC"}` |

So Reticula's handlers and the tests that call them stay as they are. It also ends an inconsistency this library listed as known: an argument written before the `*` used to register although the guide says arguments are keyword-only. It now stops the registration when the docstring describes it as an argument, and is taken for the host's otherwise.

A name the host's call does not hold is not found when the plugin is loaded, and the check, which runs no action, cannot find it. It is found by a run:

- **A package's tests run every call that is shown to an assistant once**: the example of each action and each call a skill names (`check.run_problems(dispatch, make)`, or `integrity(..., call=make)`). Reto: "the test of a plugin should call each of its proposed calls at least once." `make` gives what the host hands to a call, and where it gives a context manager that is entered for the one call: a test opens a transaction there and rolls it back. A call that its action refuses has reached the function, which is what is asked; a blank such as `"<the book's id>"` is refused that way. Anything else is a problem with its place.
- **A plugin on a host that hands over something else** answers its first call there with `[error:Unavailable] <path> was written for another server: it needs <name>, which a call here does not have`, and the log has the line. The host declares nothing.

Asked by Reto and answered no: a check that each test says which call it tests, and a last test that every call of a skill was tested. It would hang on the order of the tests and fail a run of a part of them. Running each call of a skill once does the same without it. What neither proves is that the steps of a skill, one after the other, do the task: that takes a scenario written for the skill.

The same rule may answer point 13: a parameter called `secrets` or `things` before the `*` could be handed that handle. Proposed, not built.

**Reticula's handlers are the actions** (its branch `one-source`, 1 Dec 2026): points 1 to 8 of the list above are done. The plugin is its class and the three handler modules it names; the eleven wrapper methods are gone. All 47 pages of help are the same before and after, to the character. `query`, `kind` and `depth` became `q`, `t` and `hops` in the handlers and in 392 calls of the tests. One test runs every shown call once. Its suite: 3,761 passed, 6 skipped.

Found on the way, and built here: five of Reticula's tests replace a handler in its module to make it slow or make it raise (`monkeypatch.setattr(handlers, "put", ...)`). With the function itself held by the registry, that replaced every use of the name but the dispatcher's. An action now keeps where it is defined, the module or the plugin, and calls what stands there under its name at each call.

## Package names

For Reto to say yes or no to, line by line. Looked up on PyPI and pypistats on 29 Nov 2026. "Required by" was looked up for eleven of Reto's packages only (precis-mcp, reticula-mcp, tome-mcp, grandmofty-mcp, catapult-mcp and six of the acatome family). 20 to 90 downloads a month is what mirrors and scanners give any package.

| For | Name | New or owned | What is known | Before it can be used |
|---|---|---|---|---|
| The database (part 2) | `mcp-dispatch-postgres` | new, free | | |
| Secrets and settings (part 3) | `mcp-dispatch-secrets` | new, free | | |
| Things and links (part 4) | `mcp-dispatch-things` | new, free | | |
| The index (part 5) | `mcp-dispatch-index` | new, free | | |
| The store of gripes (part 7) | `gripe-mcp` | owned, same purpose | 0.1.2, "Agent complaint box", 49 a month; `acatome-chat` requires `gripe-mcp>=0.1.0` | the next version is 0.2.0 or above; `acatome-chat` gets a last release that requires `gripe-mcp<0.2`, or is retired |
| The first plugin with a key | `wolfravant-mcp` | owned, same purpose | 0.1.1, Wolfram Alpha, 38 a month, required by none | version 0.2.0 or above; its licence looked at, if the code comes from precis (GPL) |
| A plugin that needs the network and no key | `tubescribe-mcp` | owned, same purpose | 0.1.1, YouTube transcripts, 36 a month, required by none | waits for outbound calls |
| A second plugin with a key | `perplexity-sonar-mcp` | owned, same purpose | 0.2.2, 90 a month; `acatome-chat` requires `>=0.1.0` | as for `gripe-mcp` |
| Jobs, later | `sortie-mcp` | owned, close | 0.1.13, "dependency DAGs, parallel fan-out, failure policies", 32 a month, required by none | nothing |
| Calling models, later (Reticula's open list) | `phronesitron` | owned, same purpose | 0.1.8, "Interact with ML language models from the commandline", 46 a month; who requires it was not looked up | to look up who requires it |

Recommended against:

- **`acatome-store` for things and the index.** Its description fits (storage, metadata queries, semantic search, Postgres and pgvector), but it is at 1.0.0 with 280 downloads a month, four packages require it, and it is built on SQLAlchemy, which is ruled out here.
- **`acatome-lambic` for calling models**: 501 downloads a month, and `acatome-chat` requires it.
- **Any owned name for a thing of another purpose.** The page keeps its history and nobody can guess what the package is.
- **Left as they are**: the rest of the acatome family (`acatome-chat` 265 a month, `acatome-quest-mcp` 189), `precis-summary` (required by `acatome-store` and `acatome-extract`), `chemdb-common` (required by `grandmofty-mcp` and `catapult-mcp`, and built on SQLAlchemy), `slullama`, `tome-mcp`, `wibble`.

Reto, 29 Nov: the owned names are his already, so there is nothing to reserve; the new ones (`-secrets`, `-things`, `-index`, and `-postgres`, which is free as well) can be had. A new name is taken by its first release: PyPI does not hold a name for a package that does nothing. Still to answer: what becomes of `acatome-chat`, which requires `gripe-mcp` and `perplexity-sonar-mcp` without an upper bound.

What PyPI asks of a name that is used again: a version above every one ever uploaded under it; a trusted publisher set up anew for the repository and workflow that publish it (the step that failed for this library's first tag); and whoever requires the old package without an upper bound gets the new one.

The first plugin matters beyond its name: precis-static says the kind that asks Wolfram Alpha stayed in precis for "a key, the network, a cache". `wolfravant-mcp` as a plugin is the proof of the secret store on something real.

## Ruled, and open

Ruled by Reto on 29 Nov 2026 (quoted where each is used above): a missing need makes a package answer "not set up here"; no command prints a secret; the key is named by its path; the limits of links are reasonable; no ORM; one specification, then the base, then the rest ("go for it").

Taken as agreed, said by Reto without a ruling in so many words: each service a package; Postgres as the one backend, with secrets and settings in it; the tools as they are, with the reason said.

Ruled by Reto on 1 Dec 2026 (quoted in parts 5 and 8): one source for each fact, by reflection; nothing generated but the skill files; one name for each argument; a package loads when it is first used; a broken package is found when the host is deployed, not when it is loaded; the check walks the tree, and a plugin's tests call its functions; one search with two stores; a breaking release.

Taken as agreed on 1 Dec, proposed and not objected to: the pinned contract goes; `@searches` stays; the tools' schemas stay as they are; no file of vectors.

Open:

1. **Sealing in the process**, against encrypting in the database as precis does. Explained on 29 Nov; no word yet. What it gives: the database and every backup of it hold no key. What it costs: the database cannot check who reads which secret, nor force a row for a read. precis needs that check because several roles share its database; a host here is one process with one role.
2. **No environment layer.** precis looks in the environment first, then the vault, a file, a default. Here a secret is in the store or missing. Explained; no word yet. precis's own source names what the layers cost: a value left in the environment wins over one rotated in the vault (its runbook says to run the check "from a shell that exports no provider keys"); a database that is down reads as "not set"; and every child process inherits the environment. What is lost: `export KEY=...` for a quick local run.
3. **The key for Reticula**: a file of its own for the store, or a subkey of `RETICULA_KEY_FILE` as `keystore.confirmation_key` is one, in which case `key rotate` seals the secrets again too.
4. **The key is 32 random bytes**, assumed. A password a person chose would need a slow derivation with a stored salt.
5. **A role for each module**: left out; say if it is wanted.
6. **The hint of a secret** from 24 characters, where precis shows from 12.
7. **A check on argument names**: `mcp-dispatch check` could name an action whose argument is called `password`, `secret`, `token` or `api_key`. It may be too blunt.
8. **`read` rows**: one write for each process and name, and no proof against code that goes around the store.
9. **The package names**: the table under "Package names", line by line.
10. **The three points under "Not solved"** in part 6.
11. **The gripe box** (part 7): the door built in and the store a provider, or all of it a plugin.
12. **How a plugin's thing is found and linked in Reticula.** Part 6 takes one way: a stub for each note, and the search lane cut from `node` and lifted out. The other way was put to Reto on 29 Nov and neither was chosen: every thing a plugin stores is a note (`create_atom(kind=...)`), which needs nothing built, has one text for each thing, and makes each thing a signed record.
13. **How a function reaches what part 1 puts on the plugin.** A function has no `self`, so `self.secrets` and `self.registry` have to reach it another way. Proposed: the need is the handle. A module says `things = Things("book")` once, the registry binds it at the first use of the package, and an action calls `things.put(call, ...)`; a test binds one that keeps everything in memory. And whether the method form of an action stays beside the function: "one way to do a thing" says no, and precis-static's five plugins are written as methods.
14. **Tags.** Reto, 1 Dec: "filter by tags, keyword search and embed search will all work for all kinds as a matter of course." The stub of part 4 has no tags and is narrow on purpose, and the search of part 5 takes `q`, a package, a kind and `limit`. Tags for every kind are a table beside the stub and one more argument of the search. Reticula's `search` has no argument for tags today, so that is a text to try.
15. **Where skills live on a host that has both stores.** In the Postgres store they are part of the one ranked list, and the rule for naming a guide beside notes (above .62 and within .10 of the best, for a search of two words) becomes a rule for one kind or goes; it was set by trials. Left in memory, a search answers as today.
16. **A thing that is deleted.** Reticula can empty the text of a deleted note in its record (`blank_record_content`). The pieces and vectors of the index have to go in the same transaction, or the text stays findable there.
17. **What may be put into the store in memory.** It has no "who may read". Nothing stops a plugin from putting a person's text into it.
18. **The model.** The library has one model, fixed; Reticula's is a setting. One store has one model. The bars of the skill search were measured on one set of 13 guides (`AGENTS.md`, "Known and open").
19. **Where the pool and the migrations are.** Reto, 1 Dec: "mcp-dispatch could also offer connection pools and stuff." Either the package of part 2, or an extra of this library as `mcp` is one: one version, and no requirement of one package on a certain version of another. The rule "the library knows nothing of a host's storage" is then to be said again.
20. **Things and the index as one package or two.** They stay two services with two handles, so that a host with a search of its own replaces one. The index needs things, and a filter by tags joins them. Proposed: shipped as one package until a host wants one without the other.
21. **A call that had to be repaired, on a tool that is marked destructive.** Today it runs and the answer says afterwards what was repaired. Proposed on 1 Dec, after Reto asked for a repair that is proposed and not applied: such a call is refused with the repaired call in the hint, to be sent again. On the other tools as today.

## The order of building

Each step ends with its tests, named as sentences, and with the check clean.

1. **One source for each fact** (part 8), in mcp-dispatch: the function as the action, the copies gone, a package loaded at its first use, the check that walks. A breaking release. Proved by Reticula's handlers moved onto it with its suite green and every help page as before.
2. **The store in memory** (part 5, "The first step"): the skill search behind the one interface, every answer as before.
3. **The mechanism** (part 1) and the reason for the tools (part 0), in mcp-dispatch. Proved with providers that keep everything in memory. Then the trial of its texts.
4. **`mcp-dispatch-postgres`** (part 2), lifted from Reticula. Proved by Reticula running on it with its suite green.
5. **Secrets and settings** (part 3): the first service, and it uses steps 3 and 4.
6. **Things and links** (part 4).
7. **The index** (part 5), with step 5 of part 6.
8. **Reticula provides all of them** (part 6).

Reticula 0.6.0 needs none of this. It is released first, or this delays it.
