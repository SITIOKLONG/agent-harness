# Cooperative builders

For a Git-backed project's manifest, set `builder_mode: cooperative`. The
default is `builder_mode: competitive`, which runs competing builders and
selects one scored smoke winner as before. Cooperative mode needs a configured
strategist backend that can return a structured work plan. It uses one
strategist even if a competitive challenger is configured.

A plan includes up to eight items, each with an ID, exact repo-relative file
scope, acceptance guidance, and prerequisite IDs. Ready items with disjoint
scopes can run on separate builder slots. Overlapping scopes wait, then start
from the latest integration commit. Each builder hands its own worktree to the
existing smoke verifier immediately. Smoke is a pass/fail gate here, so a
passing item need not report a numeric score. The acceptance guidance helps
the builder but does not replace the configured verifier.

The scheduler cherry-picks passing items one at a time onto
`swarm/<run-id>-integration`. A failed, blocked, or conflicting item cannot
unlock dependents. Independent successes are preserved. The project live
messages show work item outcomes, owners, and prerequisites. The usual
medium gate, red-team review, full regression gate, and publication approval
still apply to the combined candidate. An integrated item is not a published
item, and integration never merges into the default branch. The project-level
pending queue still controls when a project task can start.
