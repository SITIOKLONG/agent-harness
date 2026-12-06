import { Link } from "react-router-dom";
import type { EvolutionPolicy, EvolutionSample } from "../types";
import { isReviewAdvisory, policyName, policyRole, runEvidencePath, sourceRuns } from "./policyData";
import "./policy.css";

function phase(policy: EvolutionPolicy, enabled: boolean | undefined) {
  if (policy.status === "promoted") return enabled === false ? "Promoted · learning off" : "Promoted";
  if (policy.status === "trial") return "Trial · not promoted";
  if (policy.status === "rolled_back") return "Rolled back";
  if (policy.status === "rejected") return "Rejected · not in use";
  return policy.status.replace(/_/g, " ");
}

export function PolicyEvidence({ policy, enabled, children }: {
  policy: EvolutionPolicy; enabled?: boolean; children?: React.ReactNode;
}) {
  const p = policy;
  const e = p.evidence;
  const advisory = isReviewAdvisory(p);
  const sources = sourceRuns(p);
  const hasHeldOut = sources.some(({ label }) => label === "Held-out replay");
  return <article className="policy-card" id={`policy-${p.id}`}>
    <div className="policy-card-heading">
      <div>
        <span className="policy-label">{policyRole(p.role)} · Policy {p.id}</span>
        <h3>{policyName(p.rule)}</h3>
      </div>
      <span className="policy-phase" data-status={p.status} data-enabled={enabled}>{phase(p, enabled)}</span>
    </div>
    <p className="policy-scope">Milestone scope <code>{p.scope}</code></p>
    {advisory && <p className="small">
      This advisory only prioritizes independent review for a matching proof. It does not veto a candidate or change acceptance gates.
    </p>}
    {p.status === "trial" && advisory && <p className="small">
      {!hasHeldOut ? "The discovery fixed the proof signature. A separate held-out example is still needed."
        : e.replay_improved ? "Held-out replay improved. A later positive canary is still needed before promotion."
        : "Held-out replay has not shown an improvement."}
      {" "}This trial does not route candidates.
    </p>}
    {p.status === "trial" && !advisory && <p className="small">
      {p.role === "red_team" ? "Replay passed. This proposed check does not enforce anything while awaiting a positive canary."
        : "This alternate strategy is being tested on the next distinct candidate. It has not become the default."}
    </p>}
    {p.status === "rolled_back" && <p className="small">The saved evidence is retained. This policy is no longer in use.</p>}
    {e.rollback && <p className="small">Prior state · {e.rollback.from.replace(/_/g, " ")} ·
      {" "}<time dateTime={e.rollback.at}>{e.rollback.at.slice(0, 19).replace("T", " ")} UTC</time>
    </p>}
    {e.criterion && <p className="small">Trial criterion · {e.criterion}</p>}
    {advisory && e.declaration?.locator && <p className="policy-scope">
      Proof locator fixed at discovery <code>{e.declaration.locator}</code>
    </p>}
    {advisory && typeof e.baseline_misses === "number" && <p className="policy-result">
      {hasHeldOut && <><strong>{e.baseline_misses} → {e.candidate_misses ?? "—"}</strong> missed review alerts in held-out replay · </>}
      {e.false_alerts ?? "—"} false alerts
    </p>}
    {!advisory && typeof e.baseline_misses === "number" && <p className="policy-result">
      <strong>{e.baseline_misses} → {e.candidate_misses ?? "—"}</strong> missed cases in held-out replay
      <span> · {e.false_blocks ?? "—"} false blocks</span>
    </p>}
    {e.canary_accepted !== undefined && <p className="policy-result">
      {e.canary_accepted ? "Canary met independent milestone acceptance." : "Canary did not meet independent milestone acceptance."}
    </p>}
    {sources.length > 0 && <dl className="policy-sources">
      {sources.map(({ label, ids }) => <div key={label}>
        <dt>{label}</dt>
        <dd>{ids.map((id) => <Link key={id} to={runEvidencePath(id)} aria-label={`${label} • run ${id}`}>{id} ↗</Link>)}</dd>
      </div>)}
    </dl>}
    {!!e.checks?.length && <div className="policy-checks">
      <strong>Executed evidence</strong>
      <ul>{e.checks.map((check) => <li key={check}><code>{check}</code></li>)}</ul>
    </div>}
    {!!e.failed_gates?.length && <div className="policy-checks">
      <strong>Failed gates</strong>
      <ul>{e.failed_gates.map((gate) => <li key={gate}>{gate}</li>)}</ul>
    </div>}
    {(e.experiment || !!e.observations?.length) && <details className="policy-actions">
      <summary>Lead experiment and observations</summary>
      {e.experiment && <dl className="policy-experiment">
        <div><dt>Method</dt><dd>{e.experiment.method.replace(/_/g, " ")}</dd></div>
        <div><dt>Hypothesis</dt><dd>{e.experiment.hypothesis}</dd></div>
        <div><dt>Expected observation</dt><dd>{e.experiment.expected_observation}</dd></div>
        <div><dt>Designed by</dt><dd>{e.experiment.source}</dd></div>
        <div><dt>Registered on</dt><dd><Link to={runEvidencePath(e.experiment.registered_on)}>{e.experiment.registered_on} ↗</Link></dd></div>
      </dl>}
      {!!e.observations?.length && <ul className="policy-activity">{e.observations.map((observation) =>
        <li key={observation.run_id}><Link to={runEvidencePath(observation.run_id)}>{observation.run_id} ↗</Link>
          {" · "}{observation.reason}</li>)}</ul>}
    </details>}
    {children}
  </article>;
}

export function RecordedOutcome({ sample }: { sample: EvolutionSample }) {
  return <article className="policy-outcome">
    <div>
      <strong>{sample.outcome === "coverage_miss" ? "Coverage miss" : sample.outcome === "accepted"
        ? "Independently accepted" : sample.outcome.replace(/_/g, " ")}</strong>
      <Link to={runEvidencePath(sample.run_id)}>{sample.run_id} ↗</Link>
    </div>
    <p>{sample.reason}</p>
    <span>{sample.baseline_approved === true ? "Incumbent checks approved · " : ""}
      {sample.focused ? "Focused check recorded" : "No focused check recorded"}
      {sample.lead_trial != null ? ` · Lead trial ${sample.lead_trial}` : ""}</span>
  </article>;
}
