# Research readiness

This distinguishes optimized experiments from ordinary pass/fail software projects.

## Start with a controlled reproduction

From the repo root, with development dependencies installed:

```bash
.venv/bin/python docs/examples/servo_research.py
.venv/bin/python docs/examples/servo_research.py --codex --codex-bin /usr/local/bin/codex-vpn
```

Both commands use their own disposable Git repository, database and persistent
checkpoint. Neither uses the dashboard database or restarts a service. The first
deliberately fails to produce a candidate and shows that the next attempt gets
that failure reason. The second uses the installed Codex CLI as the builder.
The fixed simulation compares three matched seeds, then the demo explicitly
reopens the persistent checkpoint before approving the isolated publication.
It leaves the default ref at the baseline. The script keeps its artifacts for
inspection and prints their path.

This is a lightweight one-axis servo experiment, not a foot–mud or hardware
result. The reviewer can use the deterministic fallback in this isolated
example. Failure of a configured model is represented separately.

## Reproduce scoped policy learning with Codex

With the development dependencies and an authenticated Codex CLI, run either
harmless application scenario from the repository root:

```bash
.venv/bin/python docs/examples/policy_learning.py titles
.venv/bin/python docs/examples/policy_learning.py duration --codex-bin /path/to/codex
```

`titles` checks whitespace, blank entries, order and Unicode. `duration` checks
zero and hour boundaries using a class-based pytest case. Each run makes a
fresh Git repository, profile, database and durable checkpoint. It does not read
the checkout's `.env`, use a dashboard database, or launch a service.

The two incumbent patches and their general Red verdict are controlled
examples. They pass the protected regression test but supply no executed
milestone proof. The task scaffold and the approvals of the disposable
publication branches are also controlled. The Lead's experiment, canary
builder and independent acceptance reviewer use real Codex calls. Promotion
requires separate discovery and replay evidence, a later independently
accepted canary, and passing checks recorded by pytest. This demonstrates the
focused-proof policy, not the separate advisory for previously irrelevant
proof.

The result is a bounded demonstration, not a guarantee about any model run.
The default deadline is 240 seconds. Use `--model` for the Lead and reviewer if
needed. Provider failure, a rejected canary, or deadline expiration is not
counted as success. The script prints a retained artifact directory containing
`result.json`, `trace.jsonl`, the immutable published patches, and SQLite
records. On success it also verifies rollback and that the default Git ref
never advanced.

## Register a real benchmark before enabling a project

Add a `paired_benchmark` to an existing Git-backed manifest with a stable
`benchmark_id`, at least three distinct preregistered `seeds`, and a positive
`min_improvement` calibrated to known noise on that fixture. On medium and full
tiers, the existing verifier must understand `SWARM_BENCHMARK_SEEDS` (a JSON
array). It must emit the same benchmark ID, the exact per-seed scores as a
JSON object, and a finite summary `score`. Set `score: min` or `max` in the
manifest. The builder must not control the evaluator, seeds, or holdout.

The harness reruns the trusted evaluator from the clean pinned Git base. Medium
and full compare like with like. A candidate must exceed the margin in the
configured direction on every matched seed, pass the constraints, survive peer
review, and pass any required publication approval. The smoke gate ranks
candidates for investigation but does not certify an improvement. Benchmark
identity, parent reference, and seed-level deltas are recorded. This is a
conservative decision rule, not a statistical significance claim.

Use `CHECKPOINTER=sqlite` or `postgres` for restart-resumable approval. An
unreachable configured saver fails startup rather than silently switching to
memory. Retry interrupted/infrastructure runs from their original pinned base;
do not imply partially executed builder processes were resumed.

The MUD manifest remains disabled. Before a MUD run, verify that both candidate
and base snapshots are accessible to the worker and that the committed verifier
uses the same seeds and held-out walking set on both. Measure the noise floor
before choosing a threshold. A reachable tunnel alone does not establish those
conditions.
