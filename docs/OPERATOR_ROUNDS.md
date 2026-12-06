# Operator-run research experiments

In the project manifest set `workflow: paired-research` and install the locked protocol at `profiles/<project>/research-round.json`. Its repository must match the manifest repository. Open the project’s **Work → Start one run**. The Team view shows its Fleet and directed handoffs. Open the run to follow its measurements and Lead decision. To continue, choose a completed round from that project in Work. Completed rounds retain a verified checkpoint and source revision.

For an offline run on an external project use `swarm research-round`. The command works without the API, a database or the harness scheduler. Each invocation ends after recording one decision. The operator chooses when to continue.

Git software projects use the same advisory and dispatch roles. Astra diagnoses, DeepSeek writes the work order, Astra reviews it, and Sol implements the approved plan. Medium and full verification replay the pinned parent. A final Lead decision requires executed acceptance checks or a qualifying paired benchmark. The configured publication approval follows that decision.

## Run the CPU example

Use the installed project environment with Git and the Codex CLI available. Configure `DEEPSEEK_API_KEY` for the Lead and Codex access for the read-only Astra and Sol calls. The example creates a separate Git project, two training slots and an evaluation slot. It requires Linux with at least three available CPUs.

```sh
python docs/examples/paired-round/prepare.py /tmp/paired-example
swarm research-round /tmp/paired-example/round-spec.json --out /tmp/paired-example/round-1
swarm research-round /tmp/paired-example/round-spec.json --continue-from /tmp/paired-example/round-1/round.json --out /tmp/paired-example/round-2
```

Open the output `round.html` to see the final measurements, throughput events, failed cases and decision. The architecture page can also open a different `round.json`. During a run, a static server serving the round directory can display `round.html?live`. The viewer polls the atomically updated result every three seconds.

## Experiment protocol

The example generator writes a complete JSON protocol. Paths for the repository, checkpoints and split manifests resolve relative to that file. Supply an exact parent Git revision, a starting checkpoint, reference and oracle artifacts, disjoint training and evaluation source groups, seeded nominal and stress cases, milestones, one primary metric to maximize, guardrail ceilings and a failure score. Diagnostic cases appear in the report. Promotion uses the nominal and stress sets.

1. Astra reads the locked baseline factor sources and any previous round summary. It returns a diagnosis, a hypothesis and a falsification check.
2. DeepSeek Flash 1017 (`deepseek-flash`) selects one named factor per arm within the training slot budget. The controller always adds the untouched continuation control.
3. Astra reviews that matrix before launch. The Lead gets one opportunity to address a rejected plan. A second rejection records a blocked round.
4. Sol returns one literal replacement in the authorized source file for each candidate. The controller applies it to a pinned clone and records a local revision and patch. The control runs the exact parent. Each occupied slot checks hardware, availability and inference parity, reports measured throughput, and confirms release.
5. Training continues to the next cumulative milestone while separate evaluator slots score saved checkpoints. The evaluator receives fixed case IDs and seeds. Only the oracle receives the ideal-information channel. Every case needs a measurement or an explicit failure cause.
6. The bilingual report displays the reference, oracle, CTRL and candidates. An optional reporting adapter can add a narrative, or set `VISUAL_OPUS_MODEL` to an available Claude Opus model ID and configure `ANTHROPIC_API_KEY`. This data-only call occurs before the Lead decision.
7. The controller computes eligibility using external measurements. A candidate must exceed CTRL by the locked margin on both mean and worst scores in both promotion sets, with all final guardrails satisfied. The controller eliminates options that another safe option equals or exceeds on all four ranking measures and exceeds on at least one. DeepSeek chooses among the remaining options, including the original parent when it qualifies. Each handoff includes a repository, source revision, checkpoint and SHA-256. Continuation verifies the artifact and project lineage.

## Connect a workload or workers

The operator supplies executable argument arrays in `trainer` and `evaluator`. Each process receives one JSON object on stdin and writes one JSON result on stdout. The CPU example implements all actions. An optional `placement` object maps named slots to distinct launcher argument arrays. For a remote worker this can invoke an operator-installed adapter through SSH. The adapter must see the specified artifact paths, or provide shared-storage translation.

| Action | Required result |
| --- | --- |
| Trainer preflight | `idle: true`, the locked hardware class, and `inference_parity: true` |
| Train segment | Write a new checkpoint to the requested output and return actual `steps` and `steps_per_second` |
| Evaluate | Return every requested case exactly once with `id`, `completed`, `cause` and external `metrics` |
| Trainer release | Confirm `idle: true` after cleaning up the job |
| Optional visual report | Return a text `summary` from the supplied measurements and eligible options |

The local controller locks slot names across its processes. On a shared cluster the placement adapter must enforce the device lease across controllers, run candidate code in its training identity, and keep held-out inputs and the evaluator outside that identity. Slot names and file hashes alone do not implement host isolation. Keep protected evaluator programs and split manifests under operator ownership. Only declare factor files the workers may change.

All branches retain their local checkouts and evidence. A blocked round has no winner handoff. A failed individual arm remains in the decision record. Reference, oracle or control failure blocks promotion for the entire round. Starting the next round and publishing a candidate are separate operator actions.
