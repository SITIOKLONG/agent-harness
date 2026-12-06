# MUD profile (disabled by default)

This profile targets the 6-axis foot–mud model fitting code on rl-ip
(`/home/dataset/jacksit/mud/mud_ws`). It is wired but `enabled: false` until you want a real
run.

## What it optimizes

The 18-parameter surface-integral model. The verifier should:

- fit on A+B+C, **never** on the 10 walking sequences;
- report per-group Fz RMSE and the pooled RMSE;
- freeze all 18 parameters for the held-out walking evaluation;
- fail on NaN, out-of-bounds parameters, or leakage.

## Drop this into the MUD repo

`<mud_ws>/.swarm/verify.sh`:

```bash
#!/usr/bin/env bash
set -euo pipefail
tier="${1:-smoke}"
PY=/home/rl/miniconda3/envs/ming/bin/python
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True

# smoke: fewer steps, one seed; medium/full: more
case "$tier" in
  smoke)  SUB=3  ;;
  medium) SUB=20 ;;
  full)   SUB=40 ;;
esac

cd scripts
FIT_OUT="fit_${tier}_${SWARM_RUN_ID}.json" SUB="$SUB" "$PY" -u fit_multi.py
"$PY" -u eval6.py
"$PY" -u eval_walk6.py

"$PY" - "$SWARM_METRICS" "fit_${tier}_${SWARM_RUN_ID}.json" <<'PY'
import json, sys
from pathlib import Path
out, fit_path = sys.argv[1], sys.argv[2]
fit = json.loads(Path(fit_path).read_text())
m = fit.get("metrics", {})
fz = m.get("Fz", {}).get("rmse")
walk = json.loads(Path("walk6.json").read_text()) if Path("walk6.json").exists() else {}
data = {
    "passed": fz is not None and fz < 2.5,
    "score": fz,
    "metrics": {"fz_rmse": fz, "walk_fz": walk.get("Fz", {}).get("rmse")},
    "hard_constraints": [{"name": "fz_rmse", "limit": 2.5, "observed": fz, "ok": fz < 2.5}],
    "error": None if fz is not None else "no Fz metric",
}
Path(out).write_text(json.dumps(data))
PY
```

Adjust the paths and the metric extraction to the actual scripts; the contract is only
`passed` + `score` + `metrics`.

## Register

Set `enabled: true` in `profiles/mud/manifest.yaml` and make sure:

- `docker compose up -d postgres` on AGX;
- `.env` has `WORKER_URL=http://127.0.0.1:19000` and the shared token;
- the SSH tunnel `127.0.0.1:19000 -> rl-ip:9000` is running (see `infra/DEPLOY.md`);
- the MUD repo is a git repo (the profile uses `worktree: git`);
- `.swarm/` is committed and protected.

## Do not

- Do not let the builder touch `mud_data.py`, `eval6.py`, `eval_walk6.py`, or the data dirs.
- Do not report the walking sequences as a training signal; they are the held-out test.
- Do not trust a single seed; run `full` with several seeds before merging.
