# Mock project invariants

This is a toy project used to demo the harness. Treat it like a real repo.

- The verifier lives in `.swarm/` and is read-only.
- The builder may only touch `reward.py`, `model.py`, `notes/**`.
- Never hard-code a metric. Never read the verifier output to fake a score.
