# Read-only package files in a Postgres host

This reference host lives outside the dispatch wheel. It uses `mcp-dispatch-pg` 0.2.0 and the host's existing `core` schema for records, links, words, vectors, derived jobs and deployment state. It adds one record type, a unique index and write guards. No package file is a user memory. A consumer that needs an editable copy creates its own object.

## Install and publish

1. Apply the provider's migrations. Run `publication.install(db)` as the host's migration role. Reserve `pf` for `package-file` in the host registry. A conflicting allocation stops the migration. Keep the migration role separate from callers.
2. Register the host embedder in `core.embedder`. Its name must identify the model and segmentation policy. The example uses 1,000 characters with a 900-character stride. Vector parts store offsets and the record hash, so the passage is recoverable from the current text.
3. As the migration role, assign a deployment service to each collection and registered plugin. Grant the service only its assigned packages. Use separate database credentials for ordinary requests. Keep raw SQL, deployment metadata, unfiltered graph reads and derived writers inaccessible to agents.
4. On the publishing host only, use a verified build manifest containing a sorted inventory of all qualified names and `digest` over the selected names and text. Build this manifest independently of the startup scan. Load every intended publisher explicitly. Use an idle autocommit connection for each publication and worker. Missing sources fail closed.

```python
from mcp_dispatch_pg import Content
from examples.pg_host.publication import ACTOR, Release, key, publish

scope = key("main", "almanac")
Content(migration_db, actor=ACTOR).state(None, "package-file-acl." + scope, {
    "role": "package_deployer",
    "distribution": "seasonal-tables",
    "model": model.name,
})

release = Release("seasonal-tables", "2.3.0", expected_names, manifest_sha256)
publish(deployment_db, dispatch.registry, "main", "almanac", release)
```

`publish` checks the installed client version and the authorized distribution. A numeric three-part release and digest order deployments independently per package. A lower version or conflicting replay fails. On uncertain commit, inspect `Content.states(scope)` before retrying. For an explicit withdrawal ship a newer version with an empty selection and an existing directory. Clearing the text and retiring the record preserves incoming links. Reusing the name restores that ID.

## Serve requests

```python
from mcp_dispatch import package_file_plugin
from examples.pg_host.retrieval import provider

find = provider("main", model)
dispatch.add("package-file", package_file_plugin(dispatch.registry.read_tool, find=find))
```

Hand the search action a request connection through `bound.invoke`. The host's `visible` callback must check `package-file/get`, `package-file/search` and `owner/files/path` independently. The provider intersects the permitted names with the collection before searching. An empty permission set never searches all files. Use `targets` only for an authorized source, with an `allowed(name)` callback that checks get access and the same file key even after withdrawal. Do not expose generic graph routes without enforcing that visibility before expansion, counts and pagination.

Workers call `index_one(db, model)` on the shared queue. The model accepts a list of strings and returns normalized vectors. The database guard checks the selected model. The claim and record hash must still be current when the vectors are stored. While work is pending or the model is offline, search falls back to words and says so. For a model change, update the grant and enqueue the live records with the provider's `work_put` using `publication.JOB`. Use the same model for retrieval.

## Exercise it locally

Install the checkout, `mcp-dispatch-pg==0.2.0`, pytest and pytest-timeout in a separate environment. Point `PACKAGE_FILE_TEST_URL` at a disposable pgvector server with database and extension creation privileges. Set `FASTEMBED_CACHE_PATH` to a cache containing `BAAI/bge-base-en-v1.5`. Run `python -m pytest examples/pg_host` from the repository root. The tests create and drop a private database per case. The production Precis host has its own integration and upgrade cycle.
