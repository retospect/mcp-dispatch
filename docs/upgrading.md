# Upgrading mcp-dispatch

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
