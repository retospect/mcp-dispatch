# Plan a change from a specification

Record the capability, the person who needs it and a concrete example of the promised result. Capture the starting state, input, visible outcome and final state. Include a refusal case showing what must stay unchanged. Agree on the evidence before implementation.

## Governing references

Use the approved specification process in Precis `me8889541`, the factory process in `me8889696` and the dispatch design in `me8890776`. Record the governing question handles and approved revisions with the plan. This installed guide carries references only. If your project supplies a pinned question export, verify its hashes against the process owner's manifest. Keep proposals separate from approved requirements. If an authoritative answer is missing, record the open decision with its owner.

## Divide the work

Choose one verifiable result per slice. Name the files and functional unit it owns, prerequisites, source and test estimates, expected interface changes, and checks that prove the result. List additions, removals and changed signatures separately. For a planning limit, consult the installed rule for the locked version.

```sh
uv run mcp-dispatch guide rule slice.full
uv run mcp-dispatch guide rule slice.short
```

Review affected callers and shipped instructions. Follow `uv run mcp-dispatch guide testing` to connect each promised effect to a fixture and retain the evidence outside the checkout.
