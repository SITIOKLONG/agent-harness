import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api";
import type { AgentSlot } from "../types";
import { PolicyEvidence, RecordedOutcome } from "./PolicyEvidence";

export function EvolutionPanel({ project, lead }: { project: string; lead?: AgentSlot }) {
  const qc = useQueryClient();
  const { hash } = useLocation();
  const queryKey = ["evolution", project];
  const q = useQuery({ queryKey, queryFn: () => api.evolution(project), refetchInterval: 5000 });
  const rollback = useMutation({
    mutationFn: (id: number) => api.rollbackPolicy(project, id),
    onSuccess: () => { void qc.invalidateQueries({ queryKey }); },
  });
  useEffect(() => {
    if (q.isSuccess && /^#policy-\d+$/.test(hash)) document.getElementById(hash.slice(1))?.scrollIntoView();
  }, [hash, q.isSuccess]);
  return (
    <section className="policy-panel" id="policy-evolution" aria-labelledby="learning-title">
      <div className="policy-panel-heading">
        <h2 id="learning-title">Lead and Red team learning</h2>
        {q.data && <span className="policy-phase" data-status={q.data.enabled ? "promoted" : "off"}>
          {q.data.enabled ? "Learning enabled" : "Learning off · history only"}
        </span>}
      </div>
      <p className="small muted">Decisions are scoped to a milestone. Publishing still follows the protected gates and approval settings.</p>
      {lead?.status === "working" && <p className="small">Lead is planning, dispatching, or reviewing evidence.
        {lead.run_id && lead.node !== "lead:plan" && <Link className="link" to={`/r/${encodeURIComponent(lead.run_id)}`}> Open current work ↗</Link>}
      </p>}
      {q.isPending && <p className="small muted">Loading recorded policy history…</p>}
      {q.data?.dashboard_audit && <details className="policy-audit">
        <summary>Website usability · {q.data.dashboard_audit.state === "checked"
          ? `${q.data.dashboard_audit.checks.filter(c => c.passed).length} / ${q.data.dashboard_audit.checks.length} passed`
          : "current browser evidence unavailable"}</summary>
        {q.data.dashboard_audit.checked_at && <p>Chromium · {new Date(q.data.dashboard_audit.checked_at).toLocaleString()}
          {" · "}<code>{q.data.dashboard_audit.revision?.slice(0, 12)}</code></p>}
        <ul>{q.data.dashboard_audit.checks.map(c => <li key={c.key}>{c.passed ? "Passed" : "Failed"} · {c.description}</li>)}</ul>
      </details>}
      {q.data?.audit && <details className="policy-audit">
        <summary>Red team control audit · {q.data.audit.checked_items} checked · {q.data.audit.findings.length} findings</summary>
        <p className="small muted">Recorded <time dateTime={q.data.audit.checked_at}>{q.data.audit.checked_at.slice(0, 19).replace("T", " ")} UTC</time></p>
        {q.data.audit.findings.length > 0 && <ul>{q.data.audit.findings.map(({ key, reason }) =>
          <li key={key}><strong>{key}</strong> · {reason}</li>)}</ul>}
      </details>}
      {q.data && !q.data.policies.length && <p className="small muted">
        No policy changes yet. The next proposal needs recorded outcomes, not just activity.
      </p>}
      {!!q.data?.policies.length && <div className="policy-grid">{q.data.policies.map((policy) => (
        <PolicyEvidence key={policy.id} policy={policy} enabled={q.data.enabled}>
          {["promoted", "trial"].includes(policy.status) && <details className="policy-actions">
            <summary>Policy controls</summary>
            <button className="btn" disabled={rollback.isPending}
              onClick={() => rollback.mutate(policy.id)}>Roll back policy {policy.id}</button>
          </details>}
        </PolicyEvidence>
      ))}</div>}
      {!!q.data?.samples.length && <>
        <span className="policy-label">Recorded outcomes</span>
        <div className="policy-outcome-grid">{q.data.samples.slice(0, 6).map((sample) =>
          <RecordedOutcome key={sample.run_id} sample={sample} />)}</div>
      </>}
      {(q.error || rollback.error) && <p className="err small">{String(q.error || rollback.error)}</p>}
    </section>
  );
}
