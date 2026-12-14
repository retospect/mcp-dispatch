# Upgrading mcp-dispatch

## 1.0

Existing calls to `Dispatch` and `check.integrity` keep their keyword names. If you inspect signatures, use `typing.get_type_hints(RegistryOptions)` for the registry keywords that `Dispatch` forwards and `inspect.signature(Registry)` for their defaults. The check helper accepts `builtin_skills` and `doc_limit` from that set.

For assistant trials, pass a `trials.Client` to both `command` and `run_session`. The client holds the model, prompts, permitted tools, shell commands, resume ID and budget. Use `trials.Limits` for the deadline and tool-call cutoff. Pass the server configuration with each run.

```python
from mcp_dispatch import trials

client = trials.Client(model="haiku", limits=trials.Limits(timeout=120))
session = trials.run_session(prompt, directory, transcript, client=client)
```
