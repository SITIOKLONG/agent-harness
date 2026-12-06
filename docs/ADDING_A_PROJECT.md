# Adding a project

The engine never learns your domain. A project only supplies a small contract.

## 1. Put `.swarm/` in the project

```
<project>/
  .swarm/
    verify.sh          # the only judge
    manifest.yaml      # optional; the harness copy is authoritative
  AGENTS.md            # invariants for the builder
```

`verify.sh` receives the tier as `$1` and **must** write a metrics JSON file to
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
| `SWARM_RUN_ID` | unique run id |
| `SWARM_TIER` | `smoke` / `medium` / `full` |
| `SWARM_ATTEMPT` | retry counter |
| `SWARM_METRICS` | where to write `metrics.json` |
| `SWARM_WORKTREE` | the isolated checkout |
| `SWARM_REPO` | absolute path to the original repo |

## 2. Metrics contract

```json
{
  "passed": true,
  "score": 1.93,
  "metrics": {"fz_rmse": 1.93, "walk_fz": 3.11},
  "hard_constraints": [
    {"name": "nan", "limit": 0, "observed": 0, "ok": true}
  ],
  "cost": {"wall_s": 17.0},
  "artifacts": [],
  "error": null
}
```

- `passed` gates the graph.
- `score` is the scalar the search optimizes (`min` or `max`).
- Hard constraints are pass/fail; a high score with a violated constraint must set
  `passed: false`.

## 3. Register the profile

`profiles/<name>/manifest.yaml`:

```yaml
name: myproject
enabled: true
repo: /absolute/path/to/myproject
worktree: git            # git | copy
backend: local           # local | worker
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

## 4. Make the evaluation honest

The harness can only be as good as the verifier. Three rules:

1. **Tier it.** A fast smoke gate (<2 min) and an expensive full evaluation. Calibrate the
   correlation between them before trusting pruning.
2. **Hold something out.** Keep a secret held-out set that the dashboard does not show in
   detail; otherwise the agent will overfit to the visible metric.
3. **Measure noise.** Run the baseline with several seeds. A "win" smaller than the seed
   variance is not a win.

## 5. Start with one run

```bash
curl -X POST localhost:8000/api/runs \
  -H 'content-type: application/json' \
  -d '{"project":"myproject","goal":"improve the score"}'
```

Watch the pipeline in the dashboard. If the red team blocks everything, your metrics are
probably too weak — fix the verifier, not the prompt.

For a separate service, queue, and dashboard per Git repository, see
[One harness per project](INDEPENDENT_INSTALLS.md).
