"""Compare candidate and clean parent using the profile's declared paired protocol."""
import math

from .schemas import Manifest, Metrics


def compare(manifest: Manifest, parent: Metrics, candidate: Metrics) -> tuple[dict, str | None]:
    spec = manifest.paired_benchmark
    if not spec:
        raise ValueError("Paired comparison was not configured")
    if not parent.passed:
        return {}, f"Approved base did not pass the benchmark: {parent.error or 'baseline gate failed'}"
    for name, metrics in (("parent", parent), ("candidate", candidate)):
        if metrics.benchmark_id != spec.benchmark_id or set(metrics.seed_scores) != set(spec.seeds):
            return {}, f"{name} did not report the exact benchmark ID and seed set"
        if metrics.score is None or not math.isfinite(metrics.score) or not all(map(math.isfinite, metrics.seed_scores.values())):
            return {}, f"{name} reported a missing or nonfinite score"
        if any(not c.ok for c in metrics.hard_constraints):
            return {}, f"{name} failed a benchmark hard constraint"
    direction = 1 if manifest.score == "max" else -1
    deltas = {str(seed): direction * (candidate.seed_scores[seed] - parent.seed_scores[seed])
              for seed in spec.seeds}
    comparison = {"benchmark_id": spec.benchmark_id, "parent_score": parent.score,
                  "candidate_score": candidate.score, "paired_improvements": deltas,
                  "minimum_required": spec.min_improvement}
    if min(deltas.values()) <= spec.min_improvement:
        return comparison, "Candidate did not exceed the declared noise margin on every paired seed"
    return comparison, None
