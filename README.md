# agent-harness

A verifier-gated, multi-role agent loop with a live fleet dashboard.

```
 strategist → builder → verify:smoke → (debug) → verify:medium
                                   → red team → verify:full → publish
                                   ↘ prune (dead end)
```

The **verifier is the only judge**. Agents may propose changes; only a machine-checkable
measurement (tests, RMSE, benchmark, policy check) can accept them. A red-team role tries to
prove the improvement is fake before anything is published.

This repository is the **engine**. Each target project supplies a tiny contract
(`.swarm/manifest.yaml`, `.swarm/verify.sh`, `AGENTS.md`); adding a new project does not change
the engine.

External research projects can start one paired experiment from **Project → Work → Start one run**. Follow the project Fleet for handoffs and open the run for the reference, oracle, untouched control, candidate measurements and Lead decision. See [Project research protocols and offline execution](docs/OPERATOR_ROUNDS.md).

## What is in the box

- **LangGraph state machine** with five roles: strategist, builder, deterministic verifier,
  red team, publisher.
- **Stateless attempts**: the builder is a fresh process/worktree per attempt; memory lives in
  git + SQLite/Postgres, never in a long chat.
- **Sandboxing**: git worktree (or copy) per run, protected-file hash guard, allow/deny lists.
- **Tiered evaluation**: `smoke` → `medium` → `full`, so a tree search does not burn the GPU on
  bad candidates.
- **Live dashboard**: fleet topology, run pipeline, metrics, diff, red-team verdict, event
  stream, steering box, approve/reject.
- **GPU worker** for a remote box (rl-ip): three slots, per-job `CUDA_VISIBLE_DEVICES`, token
  auth.
- **Parallel fleet**: 3–5 builders and 3–5 red-team reviewers per attempt, with a live
  `working`/`resting` agent registry.
- **Writer**: merged runs get a LaTeX report and (with TeX installed) a PDF.
- **Mock profile** that exercises every path without a GPU or an API key.

## Quick start (local)

Operating manual (dashboard tour, adding a project, where to change things):
[`docs/USAGE.md`](docs/USAGE.md).

```bash
uv venv --python 3.12
uv pip install -e ".[dev]"
cd web && npm install && npm run build && cd ..

# terminal 1
PYTHONPATH=src .venv/bin/python -m uvicorn swarm.api.main:app --port 8000
# open http://127.0.0.1:8000
```

Run one end-to-end demo from the CLI:

```bash
PYTHONPATH=src .venv/bin/python -m swarm.cli run --project mock --goal "lower fz_rmse"
```

Or use the dashboard: open `mock` → type a goal → **start**.

## Configuration

Copy `.env.example` to `.env`.

| variable | meaning |
|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///./swarm.db` for local, `postgresql+asyncpg://...` for AGX |
| `CHECKPOINTER` | `memory`, `sqlite`, or `postgres` |
| `BUILDER_BACKEND` | `mock` (no model) or `codex` (Codex CLI in the worktree) |
| `CODEX_BIN` | e.g. `/usr/local/bin/codex-vpn` on AGX |
| `DEEPSEEK_API_KEY` | strategist + red team; empty ⇒ deterministic heuristic roles |
| `WORKER_URL` / `WORKER_TOKEN` | rl-ip GPU worker |
| `AUTO_APPROVE` | `true` for the demo; `false` enables the human approval interrupt |

## Profiles

- `profiles/mock/` — enabled. Deterministic synthetic verifier, no GPU, no keys.
- `profiles/mud/` — disabled. Real 6-axis foot–mud fitting on rl-ip. See
  `profiles/mud/README.md` for the `.swarm/` contract to drop into the MUD repo.

## Deployment

AGX is the control plane, rl-ip is the compute plane. See `infra/DEPLOY.md` and
`infra/systemd/`. Dashboard is served by the API; put Caddy in front for auth.

## Development

```bash
make test        # pytest
make lint        # ruff
cd web && npm run build
```

## Design rules

1. The verifier, evaluation code, data split, and `.swarm/` are read-only (hash-checked).
2. Every attempt records commit SHA, seed, command, metrics, cost, and an event stream.
3. Hard constraints are pass/fail, not bonus points.
4. A change is accepted only if it beats the parent beyond seed noise **and** the red team
   cannot show it is fake.
5. "Stateless" means a fresh process per attempt — not a fresh process per tool call.

## Status

M0–M3 implemented: engine, LangGraph roles, dashboard, worker, deployment files, tests.
The MUD profile is wired but intentionally disabled until a real run is desired.
