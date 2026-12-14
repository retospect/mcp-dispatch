"""The standard's private limits and the questions behind its checks."""

LIMITS = {
    "size.file": 400,
    "size.function": 40,
    "size.unit": 6000,
    "size.parameters": 5,
    "size.complexity": 10,
    "size.inheritance": 2,
    "tests.floor": 85,
    "tests.diff-coverage": 90,
    "tests.slow": 1,
    "tests.unit-time": 60,
    "tests.total-time": 300,
    "tests.failed": 600,
}

PLANNING = {
    "slice.full": {"source_lines": 500, "source_median": 300, "test_lines": 1500},
    "slice.short": {"source_lines": 50, "test_lines": 150},
}

# ID, title, requirement, rationale. Keep retired identities reserved.
RULES = [
    (
        "size.file",
        "File length",
        "Keep each source file within {limit} code lines.",
        "A reader can inspect a module in one sitting.",
    ),
    (
        "size.function",
        "Function length",
        "Keep each function body within {limit} code lines, excluding its docstring.",
        "Short bodies make control flow easier to follow.",
    ),
    (
        "size.unit",
        "Unit length",
        "Keep each functional unit within {limit} code lines.",
        "One concern should fit within a bounded review.",
    ),
    (
        "size.parameters",
        "Parameters",
        "Accept at most {limit} parameters as counted by Ruff PLR0913.",
        "Long argument lists make call sites hard to verify.",
    ),
    (
        "size.complexity",
        "Complexity",
        "Keep McCabe complexity at or below {limit} as counted by Ruff C901.",
        "Fewer independent paths make behavior easier to test.",
    ),
    (
        "size.inheritance",
        "Inheritance",
        "Use at most {limit} local ancestors on any inheritance path.",
        "A reader should be able to trace where behavior originates.",
    ),
    (
        "size.forwarder",
        "Redundant forwarding",
        "Remove private functions that simply forward their arguments unchanged.",
        "Every extra hop costs readers a lookup.",
    ),
    (
        "doors.literal",
        "Declared exports",
        "Give every import root one complete literal __all__ with resolvable names.",
        "Static comparison must work without importing project code.",
    ),
    (
        "doors.documented",
        "Public documentation",
        "Document each public class, method and function except initializers.",
        "Consumers need to understand the promised behavior.",
    ),
    (
        "doors.typed",
        "Public annotations",
        "Annotate parameters and return values of public calls, except self and cls.",
        "The published contract needs a comparable signature.",
    ),
    (
        "layers.listed",
        "Module assignment",
        "List each non-root module once in the layer order.",
        "Missing modules would escape dependency checks.",
    ),
    (
        "layers.down",
        "Dependency direction",
        "Import lower layers or declared public dependencies only, including for typing.",
        "One-way dependencies keep units independently testable.",
    ),
    (
        "form.layout",
        "Project inputs",
        "Supply the required project files, typed roots, owned resources and the reserved static test.",
        "Checks need the same inputs in a checkout and its wheel.",
    ),
    (
        "form.parse",
        "Readable configuration",
        "Supply valid, unambiguous Python, metadata, source ownership and test assignments.",
        "An unreadable input cannot support a passing check.",
    ),
    (
        "form.pyproject",
        "Distribution metadata",
        "Declare package metadata, licence files, the contract marker and the developer dependency group.",
        "A reproducible project has one installation contract.",
    ),
    (
        "form.pin",
        "Checker major",
        "Constrain the development checker to one major without lowering the base requirement.",
        "Downgrading can silently remove checks.",
    ),
    (
        "form.version",
        "Consistent version",
        "Match the lock, release heading and package to the project version. Keep version numbers out of prose. Refer to the manifest or requirements file.",
        "Every installed artifact must identify the same release.",
    ),
    (
        "form.bump",
        "Release comparison",
        "Apply the strongest version change since the preceding release across all units and resources.",
        "Users upgrade a distribution as a whole.",
    ),
    (
        "form.upgrading",
        "Upgrade instructions",
        "Describe the new major in docs/upgrading.md.",
        "A breaking change needs migration guidance.",
    ),
    (
        "form.generated",
        "Generated outputs",
        "Commit the source declarations, tests and intentional fixtures. Do not commit generated catalogues, inventories or reports.",
        "Derived copies can drift from their source.",
    ),
    (
        "tests.failed",
        "Completed tests",
        "Account for collection and every result. Stop a unit at {limit} cumulative seconds and record incomplete evidence.",
        "A missing result cannot establish correctness.",
    ),
    (
        "tests.slow",
        "Individual test",
        "Keep a unit test including setup and teardown within {limit} second.",
        "Slow tests make frequent checks expensive.",
    ),
    (
        "tests.unit-time",
        "Unit suite",
        "Run each unit's unit tests within {limit} seconds.",
        "Keep quick local feedback predictable.",
    ),
    (
        "tests.total-time",
        "All owned tests",
        "Run both suites of a functional unit within {limit} seconds total.",
        "Contract checks also consume the shared test budget.",
    ),
    (
        "tests.floor",
        "Coverage",
        "Execute at least {limit}% of executable lines and {limit}% of branches separately per unit.",
        "Coverage in another unit cannot compensate for missing tests.",
    ),
    (
        "tests.diff-coverage",
        "Changed lines",
        "Execute at least {limit}% of changed executable lines in each unit.",
        "Test new behavior as it is introduced.",
    ),
    (
        "tests.docstring",
        "Test intent",
        "Document the promise verified by each new or changed test.",
        "Reviewers need to see what the assertion protects.",
    ),
    (
        "tests.mutation",
        "Mutation observations",
        "Report surviving changes at eligible covered sites as advisory findings.",
        "Execution alone does not establish that assertions detect errors.",
    ),
    (
        "legacy.added",
        "New exemptions",
        "Add no exemptions after entry.",
        "Keep the scope of cleanup finite.",
    ),
    (
        "legacy.grew",
        "Growing files",
        "Repair and delist a legacy file in the same change if it grows.",
        "Do not accumulate new code on an exception.",
    ),
    (
        "legacy.stale",
        "Unused exemptions",
        "Remove an exemption once the original finding is gone.",
        "A later regression must be visible.",
    ),
    (
        "slice.full",
        "Full changes",
        "Plan at most {source_lines} source and {test_lines} test lines per change, with median planned feature source at most {source_median}.",
        "Keep implementation and review independently bounded.",
    ),
    (
        "slice.short",
        "Short changes",
        "Change at most {source_lines} source and {test_lines} test lines with no public interface change.",
        "Small corrections need a predictable scope.",
    ),
]

RETIRED: dict[str, list[str]] = {}
