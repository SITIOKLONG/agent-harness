# How to use it

## 1. Open the dashboard

AGX (ZeroTier):

```
http://10.37.138.81:8000
user: admin
password: (the one in AGX ~/agent-harness/.env, DASHBOARD_PASSWORD)
```

The API and the built dashboard are the same service. Put Caddy in front if you want TLS.

## 2. What you are looking at

**Agents**

The dashboard has an **Agents** panel: every role slot is shown as `working` or `resting`.
`BUILDER_SLOTS` and `RED_TEAM_SLOTS` are real concurrency limits; the graph fans out to that
many builders and red-team reviewers per attempt.

Current model routing (override in `.env`):

| role | default |
|---|---|
| Strategist ×1 | Codex `gpt-6.2-sol`, reasoning `high` |
| Builders ×3–5 | round-robin **Codex `gpt-6.2-sol`** and **OpenCode `deepseek-v4.1-flash`** |
| Red team ×3–5 | round-robin **DeepSeek `deepseek-flash`** and **Codex `gpt-6.2-sol`**, 5 adversarial lenses |
| Writer ×1 | DeepSeek `deepseek-flash` → LaTeX + PDF |
| Verifier / Publisher | deterministic, not an LLM |

**Fleet (`/`)**

| panel | meaning |
|---|---|
| Runs / Running / Merged / Blocked | counters for all projects |
| Events today | structured events written to the DB |
| Workers | 1 if the rl-ip GPU worker is reachable through the tunnel |
| Fleet topology | the central verifier + the desks (strategy, builders, red team, publisher, prune) |
| Message stream | live SSE feed; every row is a real event, replayable from the DB |
| Projects | click a project to open it |
| Recent runs | click a run id to inspect it |

**Project (`/p/<name>`)**

- Type a goal and press **start**. This creates a run and immediately starts the graph.
- The left list is every run for that project. Click one to inspect it.

**Run (`/r/<id>`)**

- **Pipeline**: strategize → build#N → verify:smoke → (debug) → verify:medium → red team → verify:full → publish / prune.
- **Metrics**: `score`, `passed`, per-metric values, and every hard constraint with ✓/✗.
- **Red team**: the verdict, reasons, risks, confidence. A `block` prunes the branch.
- **Steering**: write a sentence for the next strategy step (e.g. “don’t touch the friction term; focus on the landing”).
- **Live events**: the full structured log; the same rows are in the `events` table.
- **Diff**: exactly what the builder changed in the worktree.
- **Report**: merged runs get a `writer` node that produces `runs/<id>/report.tex` and, when
  `xelatex`/`pdflatex` is available, `report.pdf`. Use the **open PDF report** button on the
  run page, or `GET /api/runs/<id>/report.pdf` / `/report.tex`.

## 3. Reading a run

- `merged` — verifier passed, red team approved, publisher wrote the artifacts.
- `pruned` — the verifier failed, or the red team blocked it.
- `blocked` — the builder touched a protected/denied file (the guard stopped it before metrics).
- `failed` — the engine itself errored (check the event feed and the service log).
- `waiting_approval` — only when `AUTO_APPROVE=false`; press **approve merge** or **reject**.

A red-team block is not a bug. It means the claimed improvement was not supported by the diff,
the metric did not beat the parent, or a hard constraint failed.

## 4. Add a new project (no engine changes)

Quick path:

```bash
# from the harness repo
scripts/new_project.sh myproject /absolute/path/to/myproject
# then edit /absolute/path/to/myproject/.swarm/verify.py
```

That creates `profiles/myproject/manifest.yaml`, the project's `.swarm/` contract, and
`AGENTS.md`. The manual version is below.

A project supplies three files:

```
<project>/
  .swarm/verify.sh      # the only judge
  AGENTS.md             # invariants for the builder
  .swarm/manifest.yaml  # optional; the profile in the harness is authoritative
```

### 4.1 `verify.sh`

It receives the tier (`smoke|medium|full`) as `$1`, and must write a metrics JSON to
`$SWARM_METRICS` (or print it as the last stdout line):

```bash
#!/usr/bin/env bash
set -euo pipefail
tier="${1:-smoke}"
python3 .swarm/verify.py "$tier"
```

Environment provided by the harness:

| variable | meaning |
|---|---|
| `SWARM_RUN_ID` | run id |
| `SWARM_TIER` | tier |
| `SWARM_ATTEMPT` | retry counter |
| `SWARM_METRICS` | output path |
| `SWARM_WORKTREE` | isolated checkout |
| `SWARM_REPO` | original repo |

### 4.2 Metrics contract

```json
{
  "passed": true,
  "score": 1.93,
  "metrics": {"fz_rmse": 1.93, "walk_fz": 3.11},
  "hard_constraints": [
    {"name": "nan", "limit": 0, "observed": 0, "ok": true}
  ],
  "error": null
}
```

- `passed` gates the graph.
- `score` is the scalar the search optimizes (`min` or `max`).
- A high score with a violated hard constraint is still a failure.

### 4.3 Register the profile

Create `profiles/<name>/manifest.yaml` in this repo:

```yaml
name: myproject
enabled: true
repo: /absolute/path/to/myproject   # or a path relative to this repo
worktree: git                        # git (recommended) | copy
backend: local                       # local | worker
verify:
  smoke: bash .swarm/verify.sh smoke
  medium: bash .swarm/verify.sh medium
  full: bash .swarm/verify.sh full
allow:
  - "src/model.py"
  - "configs/**"
deny:
  - "src/hardware/**"
  - "data/**"
protected:
  - ".swarm/**"
  - "src/eval/**"
tiers:
  smoke: {timeout_s: 120}
  medium: {timeout_s: 900}
  full: {timeout_s: 3600}
roles:
  strategist: true
  builder: true
  red_team: true
  publisher: true
score: min
invariants: |
  - Never change the evaluation code or the data split.
  - The held-out set is frozen.
```

Profiles are read per request; no restart is needed after adding one. Refresh the page and the
new project appears in the nav.

### 4.4 Make the evaluation honest

1. **Tier it.** A fast smoke gate (<2 min) and an expensive full run. Measure the rank
   correlation between smoke and medium before trusting pruning.
2. **Hold something out.** Keep a secret held-out set that the dashboard does not show in
   detail, otherwise the agent will overfit to the visible metric.
3. **Measure noise.** Run the baseline with several seeds; a win smaller than the seed variance
   is not a win.

## 5. Where to change things

| you want to change | edit |
|---|---|
| project rules / allow-deny / tiers | `profiles/<name>/manifest.yaml` |
| what “better” means | the project's `.swarm/verify.sh` + metrics |
| builder prompt / backend | `src/swarm/tools/coding.py`, `BUILDER_BACKEND`, `CODEX_BIN` |
| graph order / retries / red-team gate | `src/swarm/graph.py` |
| strategist / red-team prompt | `src/swarm/roles/*.py` |
| dashboard | `web/src/` |
| secrets / endpoints | AGX `~/agent-harness/.env`, then `sudo systemctl restart swarm-api` |
| worker | rl-ip `~/agent-harness/run-worker.sh`, `.env.worker` |

After changing Python code on AGX: `git pull && sudo systemctl restart swarm-api`.

## 6. MUD example

The MUD profile is `profiles/mud/manifest.yaml` (`enabled: false`). To turn it on:

1. Put `verify.sh` in `/home/dataset/jacksit/mud/mud_ws/.swarm/` (template in
   `profiles/mud/README.md`).
2. Make the MUD repo a git repo (the profile uses `worktree: git`).
3. Set `enabled: true`, then start a run from the dashboard.
4. Run `smoke` first, compare with the baseline, then `medium`; only run `full` for finalists.

## 7. Safety

- The dashboard uses HTTP Basic auth; keep it on ZeroTier, not the public internet.
- The worker runs a project's verifier as the worker user. Treat profiles as trusted code.
- The guard stops the builder from touching `.swarm/`, eval code, data, and denied paths, but
  the builder still runs shell commands inside the worktree. Use a dedicated machine/user.

## Run tree and directed handoffs

The Project page shows run lineage. Start at the current Git HEAD or pick a
published run to branch from its recorded commit. Publishing commits to the
isolated `swarm/…` branch and does not merge into main. Historical runs without
a recorded commit remain visible but cannot serve as bases.

For Git profiles, `backtrack_limit` enables a bounded search after a prune.
Each alternative starts from the same pinned, approved base as the failed run
and receives a short failure-stage summary. Alternatives are siblings (or
separate roots when searching from the original baseline); the tree labels
which attempt triggered them. That budget counts automatic alternatives, not
builder candidates. This is a deterministic backtrack policy, not MCTS or a
global beam scheduler. The API process runs the search and existing restart
behavior marks in-flight runs interrupted instead of replaying them.

Run detail shows persisted directed handoffs with per-edge message counts.
Select an edge for its topics and slots. They represent task specs, candidates,
metrics, verdicts and retry feedback passed by the graph, not arbitrary chat.
Existing runs have no retroactive handoff records.

The `agent-harness` profile targets this repository. Run it from the repo root
with the development virtualenv installed at `.venv`, Node/npm on PATH, and a
real coding backend configured. It branches from committed files, so a fresh run only sees changes
once they are committed. Its verifier uses regression tests as a binary gate,
not a feature-quality ranking signal.

### Continuous self-improvement

Open the `agent-harness` project on the dashboard and choose **Start continuous
improvement**. The live view follows the current round. Pick a historical run to
stop following, or click **Follow current run** to switch back. **Stop after
current round** prevents any new round from starting.

The campaign alternates between dashboard usability, run correctness, and agent
coordination. Each successful round uses the previous published Git commit as
its base. It pauses when the retry budget produces no published branch or the
API restarts. Publishing never deploys the candidate or merges it into main.
The self profile runs a second independent GPT-Sol strategist and distributes
both plans over the builder slots.

The API service must have Node and npm on PATH for the self-profile frontend
gate. Set `RSI_BASE_REF` to a reviewed Git ref to seed campaigns started without
a selected parent. When starting from a different API or CLI process, events
will not appear live in this dashboard.

### Project results library

Open **Results library** on a project page. Failed approaches lists blocked,
pruned, and rejected runs, even when validation passed. Search by goal, run ID,
revision, or recorded reason. Each entry links to the run and available evidence,
including the parent run, Desk work items, and report when recorded. Uncommitted
attempts may have no candidate revision.

Approved bases lists Git publications from runs that completed the approval and
publish path. An integrated candidate awaiting approval is not an approved base.
Publication here records a commit on the isolated branch, not a merge to main,
deployment, or campaign milestone acceptance.

The read-only endpoint is `GET /api/projects/{project}/library`. Use `view`
(`failed-approaches`, `approved-bases`, or `verified`), optional literal text
`q`, and `limit` (1–50). Use the returned `next_offset` to fetch another page.
Retrieval uses run and evidence records without reading conversation history.
