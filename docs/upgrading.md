# Upgrading mcp-dispatch

## 1.1

Existing hosts keep their tools and registration choices. To offer package defaults, use `PackageFiles` on the client and register `package_file_plugin` as `package-file` on the host. Read `mcp-dispatch guide` and `mcp-dispatch guide host` for the declaration, permissions and optional search callback. Package files have no agent write action.

Skill bodies and package files use the same safe file reader. Replace symlinked guides with regular files. Keep the guide directory outside the published file tree. Skill headers, names and the guide index retain their existing meaning.

The uv upload cooldown and source distribution cleanup planned for 1.0.1 ship in 1.1.0. See `mcp-dispatch guide package` for the 48-hour cooldown.

## 1.0

Existing calls to `Dispatch` and `check.integrity` keep their keyword names. If you inspect signatures, use `typing.get_type_hints(RegistryOptions)` for the registry keywords that `Dispatch` forwards and `inspect.signature(Registry)` for their defaults. The check helper accepts `builtin_skills` and `doc_limit` from that set.

For assistant trials, pass a `trials.Client` to both `command` and `run_session`. The client holds the model, prompts, permitted tools, shell commands, resume ID and budget. Use `trials.Limits` for the deadline and tool-call cutoff. Pass the server configuration with each run.

```python
from mcp_dispatch import trials

client = trials.Client(model="haiku", limits=trials.Limits(timeout=120))
session = trials.run_session(prompt, directory, transcript, client=client)
```

### Hosts and calls

Replace the text-returning callback to `Dispatch.mount` and the old `server(call=...)` argument with a request factory. Pass `host=factory` to either method. The factory receives the MCP context and returns a fresh `Host`. The CLI equivalent is a zero-argument `request_host = "module:factory"` under `[tool.mcp-dispatch]`. Remove `call` when you configure it. Local calls without a scoped factory continue to use per-item contexts.

Use `Dispatch.execute(tool, arguments, host=host)` for a batch. Implement `visible(tool, path)` for discovery and `authorize(bound)` for preflight. Deny a call by raising `DispatchError` in authorization. In `run(bound)`, recheck permissions inside the transaction, call `bound.invoke(context)` once and return an `Outcome` after the transaction exits. Only a confirmed write can carry a receipt. On lost confirmation return `unknown` with `retry="reconcile"` unless the provider can replay that specific operation safely. Preserve earlier receipts when a later item fails.

`Bound.params` is read-only, including nested values. Lists appear as tuples to the policy. Handlers still receive the validated request. Use `bound.supplied` to distinguish omitted inputs from explicit nulls. Rebind to pick up a replaced function. Handlers returning text can keep using `Bound.run`. Clients should read the structured MCP outcome or CLI exit code. Payload text that starts with an error prefix can be a successful result.

Run `mcp-dispatch guide testing` to set up installed scenarios and the package checks. Keep generated catalogues, inventories and reports out of Git.

### Verification inputs

Use `mcp-dispatch[dev]` from the project lock. The package check exercises the current source snapshot. Supplying a comparison revision enables change checks, including advisory mutation tests. The installed workflow check records case IDs, statuses and receipt digests. Reviewers still need to decide whether the assertions demonstrate the promised effects.

The release worker must independently verify the prior promoted release. It supplies the retained JSON record in `MCP_DISPATCH_BASELINE` and the SHA-256 of those exact UTF-8 bytes in `MCP_DISPATCH_BASELINE_SHA256`. The schema 1 record identifies the distribution by `name`, `tag` and `revision`, gives the `wheel` and `inventory` digests, lists `capabilities` and records `dispositions` for removed capabilities. Only the worker may decide that a project has no prior release.

For dispatch itself the worker also supplies `MCP_DISPATCH_BOOTSTRAP_SHA256` and `MCP_DISPATCH_FIXTURES_SHA256` from its independent verification. A matching digest binds the report to the supplied data. Establishing the provenance of those inputs and authorizing promotion remain separate worker responsibilities.
