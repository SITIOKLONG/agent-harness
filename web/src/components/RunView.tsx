import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api";
import { useEventStream, mergeEvents } from "../hooks";
import type { Metrics, NodeRun } from "../types";
import { EventFeed } from "./EventFeed";
import { RunHandoffs } from "./RunHandoffs";
import { Pill } from "./Pill";
import { RecordedOutcome } from "./PolicyEvidence";
import { RunPipeline } from "./RunPipeline";
import { policyEvent, policyName, policyRole, sourceRuns } from "./policyData";

function pickMetrics(nodes: NodeRun[]): Metrics | null {
  for (const name of ["verify:full", "verify:medium", "verify:smoke"]) {
    const n = nodes.find((x) => x.name === name && x.metrics && "passed" in x.metrics);
    if (n) return n.metrics as Metrics;
  }
  return null;
}

export function RunView({ runId, showHandoffGraph = true }: { runId: string; showHandoffGraph?: boolean }) {
  const qc = useQueryClient();
  const { hash } = useLocation();
  const [steer, setSteer] = useState("");
  const q = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.run(runId),
    refetchInterval: 4000,
  });
  const { events, connected } = useEventStream(runId, () => {
    qc.invalidateQueries({ queryKey: ["run", runId] });
  });
  const history = useQuery({
    queryKey: ["events", runId],
    queryFn: () => api.events(runId, 300),
    refetchInterval: 10000,
  });
  const handoffs = useQuery({
    queryKey: ["handoffs", runId],
    queryFn: () => api.handoffs(runId),
    refetchInterval: 4000,
    enabled: showHandoffGraph,
  });
  const runEvents = events.filter((ev) => ev.run_id === runId);
  const directed = mergeEvents(handoffs.data ?? [], runEvents.filter((ev) => ev.kind === "handoff"));
  const stream = mergeEvents(history.data ?? [], runEvents);
  const project = q.data?.run.project;
  const evolution = useQuery({
    queryKey: ["evolution", project, runId],
    queryFn: () => api.evolution(project!, runId),
    enabled: !!project && hash === "#policy-evidence",
  });
  const sample = evolution.data?.samples.find((row) => row.run_id === runId);
  const decisions = stream.flatMap((event) => {
    const policy = policyEvent(event);
    return policy ? [{ event, policy }] : [];
  }).reverse();
  const referencedPolicies = evolution.data?.policies.filter((policy) =>
    sourceRuns(policy).some(({ ids }) => ids.includes(runId))) ?? [];
  const showPolicyEvidence = hash === "#policy-evidence" || decisions.length > 0;
  const runLoaded = !!q.data;

  useEffect(() => setSteer(""), [runId]);
  useEffect(() => {
    if (runLoaded && ["#policy-evidence", "#handoffs", "#library-evidence"].includes(hash))
      document.getElementById(hash.slice(1))?.scrollIntoView();
  }, [hash, runId, runLoaded]);

  const steerM = useMutation({
    mutationFn: () => api.steer(runId, steer),
    onSuccess: () => {
      setSteer("");
      qc.invalidateQueries({ queryKey: ["run", runId] });
    },
  });

  const approveM = useMutation({
    mutationFn: (ok: boolean) => api.approve(runId, ok),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", runId] }),
  });

  if (q.isLoading) return <div className="empty">loading run…</div>;
  if (q.error) return <div className="empty err">{String(q.error)}</div>;
  if (!q.data) return null;

  const { run, nodes, verdict, verdicts = [], report } = q.data;
  const metrics = pickMetrics(nodes);
  const diffNode = [...nodes].reverse().find((n) => n.diff);

  const builds = nodes.filter((n) => n.name.startsWith("build#"));
  const smokes = nodes.filter((n) => n.name.startsWith("verify:smoke#"));
  const candidateRows = builds.map((b) => {
    const candidate = b.name.slice("build#".length);
    return {
      build: b,
      smoke: smokes.find((s) => s.name === `verify:smoke#${candidate}`),
    };
  });
  const reviews = verdicts.filter((v) => v.lens && v.lens !== "aggregate");

  return (
    <div className="run-view">
      <div className="run-head card">
        <div>
          <div className="eyebrow"><Link className="link" to={`/p/${encodeURIComponent(run.project)}`}>{run.project} ↗</Link></div>
          <h2>{run.goal || "(no goal)"}</h2>
          <div className="muted mono">run {run.id} · {new Date(run.created_at).toLocaleString()}</div>
        </div>
        <div className="run-head-right">
          <Pill status={run.status} />
          <span className={connected ? "live on" : "live"}>{connected ? "live" : "offline"}</span>
          {report?.pdf && (
            <a className="btn" href={`/api/runs/${run.id}/report.pdf`} target="_blank" rel="noreferrer">
              open PDF report
            </a>
          )}
          {!report?.pdf && report?.tex && (
            <a className="btn" href={`/api/runs/${run.id}/report.tex`} target="_blank" rel="noreferrer">
              open LaTeX report
            </a>
          )}
        </div>
      </div>

      {showPolicyEvidence && <section className="policy-panel" id="policy-evidence" aria-labelledby="run-policy-title">
        <h2 id="run-policy-title">Policy evidence</h2>
        {sample && <RecordedOutcome sample={sample} />}
        {decisions.length > 0 && <>
          <span className="policy-label">Recorded at decision time</span>
          <ol className="policy-activity">{decisions.map(({ event, policy }) =>
            <li key={event.id ?? `${event.ts}-${policy.id}`}>
              {policyRole(policy.role)} · <strong>{policy.status === "trial" ? "trial, not promoted" : policy.status.replace(/_/g, " ")}</strong>
              {" · "}{policyName(policy.rule)}
            </li>)}</ol>
        </>}
        {referencedPolicies.length > 0 && <ul className="policy-activity">{referencedPolicies.map((policy) =>
          <li key={policy.id}><Link to={`/p/${encodeURIComponent(run.project)}#policy-${policy.id}`}>
            Current history for {policyRole(policy.role)} · Policy {policy.id} ↗
          </Link></li>)}</ul>}
        {!sample && !decisions.length && <p className="small muted">
          {history.isPending || evolution.isFetching ? "Loading evidence…" : "No learning outcome is recorded for this run."}
        </p>}
        {evolution.error && <p className="err small">{String(evolution.error)}</p>}
      </section>}

      {run.cost.workflow === "paired-research" ? (
        <section className="card">
          <div className="card-title">Experiment evidence
            <a className="link" href={`/rsi-architecture.html?project=${encodeURIComponent(run.project)}&run=${encodeURIComponent(run.id)}#round-panel`}>Full report ↗</a>
          </div>
          <iframe title="Paired measurements and Lead decision" style={{width:"100%", height:"64vh", border:0}}
            src={`/rsi-architecture.html?embed=1&project=${encodeURIComponent(run.project)}&run=${encodeURIComponent(run.id)}`}/>
        </section>
      ) : <><section className="card">
        <div className="card-title">
          Candidates
          <span className="muted mono">{candidateRows.length} builders</span>
        </div>
        <table className="table">
          <thead>
            <tr>
              <th>#</th>
              <th>build</th>
              <th>smoke score</th>
              <th>summary</th>
            </tr>
          </thead>
          <tbody>
            {candidateRows.map(({ build, smoke }, i) => (
              <tr key={build.id}>
                <td className="mono">{i}</td>
                <td><Pill status={build.status} /></td>
                <td className="mono">{smoke?.score ?? "—"}</td>
                <td className="muted">{(build.detail || "").slice(0, 160)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {candidateRows.length === 0 && <div className="empty">no builder candidates yet</div>}
      </section>

      <section className="card">
        <div className="card-title">Pipeline</div>
        <RunPipeline nodes={nodes} />
      </section>

      <div className="grid two" id="library-evidence">
        <section className="card">
          <div className="card-title">Metrics</div>
          {metrics ? (
            <>
              <div className="kv">
                <span>score</span>
                <b>{metrics.score ?? "—"}</b>
              </div>
              <div className="kv">
                <span>passed</span>
                <b>{String(metrics.passed)}</b>
              </div>
              {Object.entries(metrics.metrics ?? {}).map(([k, v]) => (
                <div className="kv" key={k}>
                  <span>{k}</span>
                  <b>{Number(v).toFixed(4)}</b>
                </div>
              ))}
              {(metrics.hard_constraints ?? []).map((h) => (
                <div className="kv" key={h.name}>
                  <span>{h.name} ≤ {h.limit}</span>
                  <b className={h.ok ? "ok" : "bad"}>{h.observed} {h.ok ? "✓" : "✗"}</b>
                </div>
              ))}
              {metrics.error && <div className="err small">{metrics.error}</div>}
            </>
          ) : (
            <div className="empty">no metrics yet</div>
          )}
        </section>

        <section className="card">
          <div className="card-title">Red team</div>
          {verdict ? (
            <>
              <div className="kv"><span>decision</span><Pill status={verdict.decision} /></div>
              <div className="kv"><span>confidence</span><b>{verdict.confidence.toFixed(2)}</b></div>
              <ul className="reasons">
                {verdict.reasons.map((r, i) => <li key={i}>{r}</li>)}
              </ul>
              {verdict.risks?.length > 0 && (
                <>
                  <div className="sub-title">risks</div>
                  <ul className="reasons risk">
                    {verdict.risks.map((r, i) => <li key={i}>{r}</li>)}
                  </ul>
                </>
              )}
              {reviews.length > 0 && (
                <>
                  <div className="sub-title">reviews</div>
                  {reviews.map((v, i) => (
                    <div className="review-row" key={i}>
                      <Pill status={v.decision} />
                      <span className="mono muted">{v.lens}</span>
                      <span className="review-reason">{(v.reasons || [])[0]}</span>
                    </div>
                  ))}
                </>
              )}
            </>
          ) : (
            <div className="empty">no verdict yet</div>
          )}
        </section>
      </div>

      </>}
      <div className="grid two">
        {run.cost.workflow !== "paired-research" && <section className="card">
          <div className="card-title">Steering</div>
          <textarea
            className="input area"
            placeholder="Tell the next strategize step what to focus on…"
            value={steer}
            onChange={(e) => setSteer(e.target.value)}
          />
          <div className="row">
            <button className="btn" disabled={!steer.trim() || steerM.isPending} onClick={() => steerM.mutate()}>
              inject steering
            </button>
            {run.status === "waiting_approval" && (
              <>
                <button className="btn ok" onClick={() => approveM.mutate(true)}>approve merge</button>
                <button className="btn danger" onClick={() => approveM.mutate(false)}>reject</button>
              </>
            )}
          </div>
        </section>}

        <section className="card">
          <div className="card-title">Live events <span className={connected ? "live on" : "live"}>{connected ? "streaming" : "offline"}</span></div>
          <EventFeed events={[...stream].reverse()} height={300} />
        </section>
      </div>

      {handoffs.error && <div className="err small">{String(handoffs.error)}</div>}
      {showHandoffGraph ? <RunHandoffs key={runId} events={directed} project={run.project} />
        : <Link className="link small" to={`/r/${encodeURIComponent(runId)}#handoffs`}>Open this run’s directed handoffs ↗</Link>}

      {run.cost.workflow !== "paired-research" && <section className="card">
        <div className="card-title">Diff</div>
        <pre className="diff">{diffNode?.diff || "no diff yet"}</pre>
      </section>}
    </div>
  );
}
