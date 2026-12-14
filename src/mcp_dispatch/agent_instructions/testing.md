# Test the installed behavior and prove a release

Use `uv sync --locked` in the selected Git worktree. Run `uv run mcp-dispatch check package` for local feedback. Pass `--base REV` to include change checks. The command writes a single JSON result to stdout. Use a disposable destination outside the checkout if retaining it.

Commit the source declarations, tests and intentional fixtures. Do not commit generated catalogues, inventories or reports.

## Give each test an owner

Assign each source and test to a functional unit in `[tool.mcp-dispatch.standard]`. Name shared integration tests separately. Mark a test using a real service, process or network with `@pytest.mark.contract`. Leave `tests/test_standard.py` as generated. Its static call avoids a recursive measured run. Run focused pytest cases during development, then check the whole package.

For a diagnostic, open its installed rule, for example `uv run mcp-dispatch guide rule tests.diff-coverage`. Review advisory mutation survivors by adding an assertion that distinguishes the promised behavior from the altered expression.

A previous tag can predate the package standard. A package initializer containing only a docstring and a literal assignment to `__version__` has no public names of its own. The comparison still checks its submodules and plugin entry points. The current package must declare `__all__` explicitly. Never rewrite a release tag to supply missing metadata.

## Exercise a plugin or host

Point `scenarios` under `[tool.mcp-dispatch]` at a test provider such as `tests.workflows:provider`. The provider supplies `(cases, make)`. Use the same cases with `mcp_dispatch.check.check_scenarios(dispatch, cases, make)` in pytest. Give each advertised capability a stable pair of capability and case IDs. The fixture context manager `make()` yields a request-scoped Host and isolated fixture, then disposes of both.

To run those cases in pytest, put the provider and a test named `test_installed_scenarios` in the same collected module, for example `tests/test_workflows.py`. Use the same `dispatch` instance, case functions and fixture factory in both. If the project selects a host, point it at that same instance. Otherwise expose `dispatch` at module level. With no assigned test, the checker runs the provider once after the tests.

In each case call `send(tool, arguments)`, inspect the ordered outcomes and assert the resulting fixture state. Include a successful effect, a refusal preserving state and a disabled capability. For a skill, try representative questions, require the intended guide first, then perform its calls in order. Check that the promised outcome actually occurred. Keep each case implementation in one place. A plain library needs no scenario provider.

## Release evidence

Read `uv run mcp-dispatch check release --help`. The release worker checks the identified wheel with the matching locked environment, a verified comparison base and independently retained release history. An example command in a provisioned worktree is `uv run mcp-dispatch check release --wheel FILE --base REV`. Replace both placeholders. Retain the report, test and scenario results, catalogue and artifact digests outside the project. Compare changed assistant-facing text against the previous release in fresh-assistant trials. An incomplete result cannot certify a release. Neither check publishes the package.
