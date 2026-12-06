import type { Ev, EvolutionPolicy } from "../types";

const REVIEW_ADVISORY = "review_repeated_irrelevant_proof";

const names: Record<string, string> = {
  require_focused_proof: "Require an executed acceptance check before publishing",
  [REVIEW_ADVISORY]: "Review advisory for repeated irrelevant proof",
  proof_first_trial: "Reproduce the gap before changing the implementation",
};

export const policyName = (rule: string) => names[rule] ?? rule;
export const policyRole = (role: string) => role === "red_team" ? "Red team" : role === "lead" ? "Lead" : role;
export const isReviewAdvisory = (policy: EvolutionPolicy) =>
  policy.rule === REVIEW_ADVISORY || policy.evidence.comparison === "missed_review_alerts";

export function policyEvent(event: Ev): EvolutionPolicy | undefined {
  if (event.kind !== "decision" || event.node !== "evolution") return;
  const policy = event.data?.policy;
  if (!policy || typeof policy !== "object") return;
  const p = policy as Partial<EvolutionPolicy>;
  if (typeof p.id === "number" && typeof p.role === "string" && p.role === event.role &&
      typeof p.rule === "string" && typeof p.status === "string" && typeof p.scope === "string" &&
      p.evidence && typeof p.evidence === "object") return p as EvolutionPolicy;
}

export function sourceRuns(policy: EvolutionPolicy) {
  const e = policy.evidence;
  const heldOut = Array.isArray(e.held_out) ? e.held_out.filter((id) =>
    id !== e.positive_canary && (!isReviewAdvisory(policy) || id !== e.discovered_on)) : [];
  return [
    { label: "Discovery miss", ids: e.discovered_on ? [e.discovered_on] : [] },
    { label: "Held-out replay", ids: heldOut },
    { label: "Positive canary", ids: e.positive_canary ? [e.positive_canary] : [] },
    { label: "Incumbent misses", ids: Array.isArray(e.incumbent_failures) ? e.incumbent_failures : [] },
    { label: "Lead canary", ids: e.canary_run ? [e.canary_run] : [] },
  ].filter(({ ids }) => ids.length);
}

export const runEvidencePath = (id: string) => `/r/${encodeURIComponent(id)}#policy-evidence`;
