#!/usr/bin/env python3
"""Deterministic mock verifier.

Score = base(run_id) - improvement(notes/improvement.txt)

A few run ids fail on their first attempt so the retry/backtrack path is
exercised. Everything is a pure function of the run id, tier and attempt.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path


def main() -> None:
    tier = os.environ.get("SWARM_TIER", "smoke")
    run_id = os.environ.get("SWARM_RUN_ID", "demo")
    attempt = int(os.environ.get("SWARM_ATTEMPT", "0"))
    out = Path(os.environ.get("SWARM_METRICS", "metrics.json"))
    cwd = Path.cwd()

    digest = hashlib.sha256(run_id.encode()).hexdigest()
    h = int(digest[:8], 16)
    base = 1.90 + (h % 100) / 1000.0

    delta = 0.0
    model_py = cwd / "model.py"
    if model_py.exists():
        match = re.search(r"^IMPROVEMENT\s*=\s*([0-9.]+)", model_py.read_text(), re.M)
        if match:
            delta = float(match.group(1))
    else:
        improvement = cwd / "notes" / "improvement.txt"
        if improvement.exists():
            try:
                delta = float(improvement.read_text().strip())
            except ValueError:
                delta = 0.0

    score = round(base - delta, 4)

    # deterministic transient failure on the first attempt for 1 in 11 runs
    transient = (h % 11 == 0) and attempt == 0
    time.sleep({"smoke": 1.0, "medium": 2.0, "full": 3.0}.get(tier, 1.0))

    hard = [
        {"name": "fz_rmse", "limit": 2.5, "observed": score, "ok": score <= 2.5},
        {"name": "nan", "limit": 0.0, "observed": 0.0, "ok": True},
    ]
    data = {
        "run_id": run_id,
        "tier": tier,
        "passed": (not transient) and all(x["ok"] for x in hard),
        "score": score,
        "metrics": {"fz_rmse": score, "walk_fz": round(score * 1.2, 4)},
        "hard_constraints": hard,
        "cost": {"wall_s": 1.0},
        "artifacts": [],
        "error": "simulated transient failure" if transient else None,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2))
    print(json.dumps(data))


if __name__ == "__main__":
    main()
