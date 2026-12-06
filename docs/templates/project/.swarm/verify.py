#!/usr/bin/env python3
"""Project verifier template.

Contract:
  - read tier from $SWARM_TIER (smoke | medium | full)
  - write a metrics JSON to $SWARM_METRICS
  - exit non-zero only for infrastructure errors, not for a failed candidate

Replace the TODO with your real tests / fit / benchmark.
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def evaluate(tier: str) -> dict:
    # TODO: run your evaluation. Example: pytest, a training fit, a benchmark.
    score = 0.0
    passed = True
    hard = [
        # Example: {"name": "tests", "limit": 1, "observed": 1, "ok": True},
    ]
    return {
        "passed": passed and all(h["ok"] for h in hard),
        "score": score,
        "metrics": {"score": score},
        "hard_constraints": hard,
        "cost": {},
        "artifacts": [],
        "error": None,
    }


def main() -> None:
    tier = os.environ.get("SWARM_TIER", "smoke")
    out = Path(os.environ["SWARM_METRICS"])
    data = evaluate(tier)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, indent=2))
    print(json.dumps(data))


if __name__ == "__main__":
    main()
