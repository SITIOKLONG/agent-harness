# Project invariants

The builder reads this file before every attempt.

- The verifier lives in `.swarm/` and is read-only.
- Do not modify evaluation code, data, hardware parameters, or the held-out split.
- Only change the files listed in the profile's `allow` list.
- Make the smallest change that could improve the measured score.
- Explain the change in one sentence.
