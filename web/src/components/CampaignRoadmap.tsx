import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import type { RsiCampaign } from "../types";
import { Pill } from "./Pill";
import { runEvidencePath } from "./policyData";

const actions: Record<string, string> = {
  review_unavailable: "Independent review unavailable",
  evidence_retry: "Repair evidence and retry",
  accepted: "Milestone accepted",
  deferred: "Workstream deferred",
  blocked: "Workstream blocked",
};

export function CampaignRoadmap({ campaign }: { campaign: RsiCampaign }) {
  const qc = useQueryClient();
  const queryKey = ["roadmap", campaign.id];
  const roadmap = useQuery({
    queryKey, queryFn: () => api.roadmap(campaign.id), refetchInterval: 2500,
  });
  const [reviewKey, setReviewKey] = useState("");
  const [reason, setReason] = useState("");
  const refresh = () => {
    void qc.invalidateQueries({ queryKey });
    void qc.invalidateQueries({ queryKey: ["rsi"] });
  };
  const review = useMutation({
    mutationFn: (action: "accept" | "retry") =>
      api.reviewMilestone(campaign.id, reviewKey, action, reason.trim()),
    onSuccess: () => { setReviewKey(""); setReason(""); refresh(); },
  });
  const resume = useMutation({
    mutationFn: () => api.resumeCampaign(campaign.id), onSuccess: refresh,
  });
  const plan = roadmap.data;
  const items = plan?.items ?? [];
  const decision = plan?.decisions[0];
  const pausedForReview = campaign.auto_evidence === true && campaign.status === "paused" &&
    decision?.action === "review_unavailable" &&
    items.some((item) => item.status === "review" && item.run_id === decision.data?.run_id);
  const title = (key: string | null) => items.find((item) => item.key === key)?.title;
  const waiting = items.some((item) => item.status === "review");
  const blockers = items.some((item) => item.blocker && item.status !== "accepted");
  const ready = items.some((item) => item.status === "pending" && (!blockers || item.blocker) &&
    item.depends_on.every((key) => items.some((row) => row.key === key && row.status === "accepted")));
  const error = roadmap.error || review.error || resume.error;

  return (
    <section id="campaign-lead" className="campaign-roadmap" aria-label="Campaign Lead and workstreams">
      <div className="card-title">Project Lead roadmap <Pill status={campaign.status} /></div>
      <p>{campaign.goal}</p>
      <div className="campaign-workstreams">
        <div>
          <div className="sub-title">Lead</div>
          {title(decision?.work_key ?? null) && <strong>{title(decision!.work_key)}</strong>}
          <p className="small">{decision?.reason ?? campaign.note}</p>
          {plan?.accepted_run
            ? <Link to={`/r/${plan.accepted_run}`} className="link small">Accepted base {plan.accepted_run}</Link>
            : plan?.base_ref && <span className="small muted">Initial base {plan.base_ref.slice(0, 12)}</span>}
          {plan && campaign.status === "paused" && !waiting && ready &&
            <p><button className="btn" disabled={resume.isPending} onClick={() => resume.mutate()}>Resume roadmap</button></p>}
          {pausedForReview && <>
            <p className="small">The candidate was retained. This is a review outage, not a rejected result.</p>
            <button className="btn" disabled={resume.isPending} onClick={() => resume.mutate()}>Retry independent review</button>
          </>}
        </div>
        <div>
          <div className="sub-title">Workstreams</div>
          {!items.length && <p className="small muted">{roadmap.isPending || campaign.status === "running"
            ? "Planning the roadmap…" : "No roadmap for this campaign."}</p>}
          {items.map((item) => (
            <article className="campaign-workstream" key={item.key}>
              <div className="row"><strong>{item.title}</strong><Pill status={item.status} />
                {item.blocker && <span className="badge">Corroborated blocker</span>}</div>
              <p className="small muted">{item.acceptance}</p>
              <p className="small muted">Priority {item.priority}
                {item.depends_on.length > 0 && ` · After ${item.depends_on.map(title).join(", ")}`}
              </p>
              {item.evidence.report && <p className="small">{item.evidence.report}
                {item.evidence.reported_run && <> <Link className="link" to={`/r/${item.evidence.reported_run}`}>Source run</Link></>}
              </p>}
              {item.run_id && <Link className="link small" to={`/r/${item.run_id}`}>Run evidence</Link>}
              {item.status === "review" && <p className="small">Gate passed and candidate published. Acceptance is pending.</p>}
              {campaign.status === "paused" && !pausedForReview && ["review", "blocked"].includes(item.status) &&
                (reviewKey === item.key ? <div className="row">
                  <input className="input" aria-label="Review rationale" value={reason} maxLength={1200}
                    onChange={(e) => setReason(e.target.value)} />
                  {item.status === "review" && <button className="btn" disabled={!reason.trim() || review.isPending}
                    onClick={() => review.mutate("accept")}>Accept milestone</button>}
                  <button className="btn" disabled={!reason.trim() || review.isPending}
                    onClick={() => review.mutate("retry")}>Retry milestone</button>
                </div> : <button className="btn" onClick={() => { setReviewKey(item.key); setReason(""); }}>Review</button>)}
            </article>
          ))}
        </div>
      </div>
      {!!plan?.decisions.length && <details className="campaign-decisions">
        <summary>Lead decision history ({plan.decisions.length})</summary>
        <ol>{plan.decisions.map((entry) => <li key={entry.id}>
          <strong>{actions[entry.action] ?? entry.action.replace(/_/g, " ")}</strong>
          {title(entry.work_key) && <span> · {title(entry.work_key)}</span>}
          <p>{entry.reason}</p>
          {entry.data?.run_id && <Link className="link" to={runEvidencePath(entry.data.run_id)}>Source run {entry.data.run_id} ↗</Link>}
          {entry.data?.next_check && <p>Next check · {entry.data.next_check}</p>}
          {!!entry.data?.checks?.length && entry.action === "accepted" && <p>Executed evidence · <code>{entry.data.checks.join(", ")}</code></p>}
        </li>)}</ol>
      </details>}
      {error && <div className="err small">{String(error)}</div>}
    </section>
  );
}
