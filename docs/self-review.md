# Agent-harness self-review

Three paths stay independent. Cooperative items use the configured smoke verifier
on a pinned commit. The candidate red team reads the work order and diff and
challenges fidelity and reproducibility. The final regression and approval path
still controls publication. The proactive reviewer is observational and does
not approve candidates, run verifiers, execute candidate code, or call models.

The API service wakes one dispatcher on a substantive Git publication and
checks for a due idle review at least every five seconds while running normally.
Set `SELF_REVIEW_INTERVAL_S` (default 900) and `SELF_REVIEW_TIMEOUT_S` (default
15, maximum 60). A due tick and pending publish share a claim. Missed ticks
coalesce, and idle-only reviews do not re-review a published revision.
Publish requests are durable, keyed by commit and bound to their source run.
Empty changes do not create review requests.

Claims use the Desk lease lifetime and generation fence, without taking Desk
worker slots. An expired publish claim can be reclaimed with a new generation.
Late results cannot write findings. Pause suppresses new claims without
canceling an active review. Resume restores the next due time in project status.

The reviewer checks recorded gate and scope evidence, dependency graphs, stale
claims, queue ownership, and handoff attribution within the project. Findings
are deduplicated by evidence identity and held in the existing queue for
human triage. Release makes a finding eligible for normal queue dispatch.
Dismissal preserves its evidence and deduplication key.
