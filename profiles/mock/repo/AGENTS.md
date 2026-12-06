# Mock project invariants

This is a toy project used to demo the harness. Treat it like a real repo.

- The verifier lives in `.swarm/` and is read-only.
- The builder may only touch `reward.py`, `model.py`, `notes/**`.
- Never hard-code a metric. Never read the verifier output to fake a score.

## Toy knob

This is a synthetic project: the verifier reads `IMPROVEMENT` from `model.py`. Increase it
(e.g. `0.04`) to simulate a better model. That is the intended change for the mock profile.
