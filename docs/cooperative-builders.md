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

## Two-project Supply smoke

The existing builder pool sets a **shared builder cap per coordinator process**,
not a cap per project or on verification. The project queue orders project
tasks separately. Within a cooperative run, plan order is the dispatch order
among eligible items, and Desk grants exclusive work-item leases.

The example uses two builder slots and three disjoint scopes. Project A lists
`A2.txt` first, but A2 needs A1's integrated change to `A1.txt`. While A1
holds its lease and a builder slot, independent B1 writes `B1.txt` in project B
and integrates using the other slot. Repeated A1 claims are rejected. A2
requests no slot while blocked, then builds from A1's integrated commit.
The smoke uses local Git worktrees and scripted builders and checks, with no
model calls or publication.

Run from the repository root in the project's Python environment:

```sh
smoke_dir=$(mktemp -d /tmp/swarm-supply.XXXXXX)
BUILDER_SLOTS=2 DATABASE_URL="sqlite+aiosqlite:///$smoke_dir/swarm.db" \
  RUNS_DIR="$smoke_dir/runs" PYTHONDONTWRITEBYTECODE=1 \
  python -m pytest -p no:cacheprovider --basetemp="$smoke_dir/pytest" \
  docs/test_supply_dispatch.py
```
