# Architecture

```
                    ┌──────────────── AGX ────────────────┐
                    │  FastAPI  ──  SSE  ──  React dashboard │
                    │     │                                  │
                    │  LangGraph StateGraph                  │
                    │  strategize → build → verify → red →   │
                    │  publish        ↑         │            │
                    │               debug      prune          │
                    │     │                                  │
                    │  SQLite / Postgres (runs, events)      │
                    └─────┼──────────────────────────────────┘
                          │ ZeroTier + token
                    ┌─────▼──────── rl-ip ───────────────────┐
                    │  worker: 3 GPU slots                   │
                    │  runs <project>/.swarm/verify.sh       │
                    └────────────────────────────────────────┘
```

## Graph

`src/swarm/graph.py` builds a `StateGraph(SwarmState)` per run:

| node | role | what it does |
|---|---|---|
| `strategize` | strategist | reads recent runs + steering, emits a compact `TaskSpec` |
| `build` | builder | creates a worktree, runs the builder backend, checks the guard, produces a diff |
| `verify:smoke` | verifier | fast gate; on failure → `debug` (bounded retries) |
| `verify:medium` | verifier | real evaluation; failure → `prune` |
| `red_team` | red team | adversarial review of diff + metrics; `approve` / `block` |
| `verify:full` | verifier | final confirmation (seeds, full tier) |
| `publish` | publisher | writes artifacts/knowledge, merges; optional human `interrupt()` |
| `prune` | orchestrator | marks the branch dead; the scheduler can backtrack |

Every node emits structured `Event` rows; the dashboard streams them over SSE and replays them
from the database. The graph state is persisted by the LangGraph checkpointer (memory by
default; `sqlite`/`postgres` for durable resume).

## Stateless attempts

The builder is **not** a long-running chat. Each candidate gets:

- a fresh worktree (git branch `swarm/<run_id>` or a copy),
- a fresh CLI process or a deterministic mock. Codex uses `codex exec --ephemeral`.
  OpenCode starts a new session with `run`, without a session ID or continuation flag.
  The compatibility retry without `--standalone` also starts a new session.
- a prompt containing the current goal, task summary, focus paths, hints, project invariants,
  allowed paths, and any smoke error from the current run's previous attempt (up to 1,000
  characters of combined error text).

In the competitive follow-up path, the strategist gets the current project's name, goal,
steering, invariants, and allowed paths. Its recent-run context contains at most eight rows
from that project, including the active run when present. Each row contributes only a run ID,
status, and `best_score` (currently the minimum recorded node score, or None). An automatic
backtrack can also supply a prune-stage hint, clipped to 1,000 characters in the prompt.
Builders receive the newly generated task fields, not the strategist's recent-run list.

Neither prompt replays event messages, prior run goals or timestamps, stored node details,
provider session IDs, or chat transcripts. Git/worktrees, run artifacts, and run-scoped
events are separate from provider chat state. The fake-CLI regression in
`src/swarm/test_fresh_roles.py` checks this at the outgoing invocation boundary, not inside
provider storage.

## Guard

`tools/guard.py` snapshots the worktree before/after and rejects:

- changes to `protected` files (verifier, eval code, `AGENTS.md`),
- changes to `deny` paths (data, hardware params),
- changes outside `allow` (when an allow-list is set).

The guard is deterministic and runs before any metric is trusted.

## Scoring

`Metrics` is a fixed schema:

```json
{
  "passed": true,
  "score": 1.9,
  "metrics": {"fz_rmse": 1.9},
  "hard_constraints": [{"name": "fz_rmse", "limit": 2.5, "observed": 1.9, "ok": true}],
  "error": null
}
```

`score` direction is per-profile (`min` or `max`). Hard constraints are pass/fail.

## Why LangGraph

Multi-role orchestration does not require LangGraph. We use it for **checkpointing, replay,
streaming and human-in-the-loop** — the things the dashboard needs. The ReAct loops for the
strategist/red team are implemented locally (`llm.react`) so we are not exposed to
`create_react_agent` API churn.

## Extending

- New project: add `.swarm/` to that project and a `profiles/<name>/manifest.yaml`.
- New role: add a node + conditional edge; keep the verifier deterministic.
- New builder: implement `tools/coding.build` for another CLI; keep it stateless.
- New dashboard panel: read from `/api/events`, `/api/runs`, `/api/stats`.
