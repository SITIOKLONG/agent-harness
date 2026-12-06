import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation } from "react-router-dom";
import { api, DeploymentApiError, deploymentPath } from "../api";
import type { DeploymentRequest, Deployments } from "../types";
import { runEvidencePath } from "./policyData";
import "./deployment.css";

const ACTIVITY = {
  approved: "Host approved",
  staged: "Staged on host",
  activating: "Activation in progress",
  active: "Active · confirmed by host",
  rolled_back: "Rolled back",
  failed: "Activation failed",
} as const;

const REVISION = /^[0-9a-f]{40}$/;
const clock = (stamp: string) => {
  const date = new Date(stamp);
  return Number.isNaN(date.valueOf()) ? stamp : date.toLocaleString();
};

export function deploymentReceipt(request: DeploymentRequest) {
  const receipt = request.activation;
  return receipt && receipt.project === request.project && receipt.run_id === request.run_id &&
    receipt.revision === request.revision ? receipt : null;
}

function DeploymentOutcome({ request }: { request: DeploymentRequest }) {
  const receipt = deploymentReceipt(request);
  const followup = request.followup;
  return <article className="deploy-record">
    <div className="deploy-heading">
      <div>
        <strong>Run <Link to={runEvidencePath(request.run_id)}>{request.run_id} ↗</Link></strong>
        <code className="deploy-revision">{request.revision}</code>
      </div>
      <span className="deploy-state" data-state={receipt?.state ?? "awaiting"} role="status">
        {receipt ? ACTIVITY[receipt.state] : "Awaiting host approval"}
      </span>
    </div>
    <p className="small muted">
      Requested <time dateTime={request.requested_at}>{clock(request.requested_at)}</time>
      {receipt && <> · Host reported <time dateTime={receipt.updated_at}>{clock(receipt.updated_at)}</time></>}
    </p>
    {!receipt && <p className="small">Download the exact request and give it to the release operator for separate approval on the host.</p>}
    {receipt?.state === "rolled_back" && <p className="small">The activation was rolled back on the release host.</p>}
    {receipt?.state === "failed" && <p className="small">The host reported a failure. Review the host outcome before requesting another deployment.</p>}
    <a className="link small" href={deploymentPath(request.project, request.run_id)}
      download={`deployment-${request.run_id}.json`}>Download immutable request JSON ↓</a>
    {request.follow_up_goal && <div className="deploy-followup">
      <strong>Next improvement</strong>
      <p>{request.follow_up_goal}</p>
      {followup ? <>
        <p className="small">Campaign {followup.status.replace(/_/g, " ")}
          {followup.campaign_id && <> · <code>{followup.campaign_id}</code></>}
          {followup.run_id && <> · <Link to={runEvidencePath(followup.run_id)}>Next run {followup.run_id} ↗</Link></>}
        </p>
        {followup.revision && <p className="small">Started from <code className="deploy-revision">{followup.revision}</code></p>}
        {followup.work_status && <p className="small">Milestone {followup.work_status.replace(/_/g, " ")}</p>}
        {followup.result_revision && <p className="small">Next run published <code className="deploy-revision">{followup.result_revision}</code></p>}
        {!!followup.checks?.length && <details className="small">
          <summary>Executed checks ({followup.checks.length})</summary>
          <ul>{followup.checks.map((check) => <li key={check}><code>{check}</code></li>)}</ul>
        </details>}
      </> : <p className="small muted">
        {receipt?.state === "active" ? "Waiting for the next campaign to be recorded."
          : receipt?.state === "rolled_back" || receipt?.state === "failed" ? "No follow-up started from this failed activation."
            : "Starts only after the host confirms successful activation."}
      </p>}
    </div>}
  </article>;
}

export function DeploymentPanel({ project }: { project: string }) {
  const qc = useQueryClient();
  const { hash } = useLocation();
  const queryKey = ["deployments", project];
  const data = useQuery({
    queryKey, queryFn: ({ signal }) => api.deployments(project, signal),
    refetchInterval: (query) => query.state.error instanceof DeploymentApiError &&
      [401, 404, 503].includes(query.state.error.status) ? false : 7000,
    retry: false,
  });
  const health = useQuery({
    queryKey: ["release-health"], queryFn: ({ signal }) => api.releaseHealth(signal),
    refetchInterval: 10000, retry: false,
  });
  const [selected, setSelected] = useState("");
  const [goal, setGoal] = useState("");
  const [confirmation, setConfirmation] = useState<{ runId: string; revision: string; goal: string } | null>(null);
  const requested = data.data?.requests ?? [];
  const options = data.data?.eligible_runs?.filter((candidate) => REVISION.test(candidate.revision) &&
    !requested.some((request) => request.run_id === candidate.run_id)) ?? [];
  const candidate = options.find((option) => option.run_id === selected) ?? options[0];
  const liveRevision = (REVISION.test(health.data?.release_ref ?? "") && health.data?.release_ref)
    || data.data?.live_revision;
  const current = requested.flatMap((item) => {
    const receipt = deploymentReceipt(item);
    return receipt?.state === "active" && (!liveRevision || receipt.revision === liveRevision) ? [receipt] : [];
  }).sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at))[0];
  const order = [...requested].sort((a, b) => Date.parse(b.requested_at) - Date.parse(a.requested_at));
  const stillEligible = confirmation != null && options.some((item) =>
    item.run_id === confirmation.runId && item.revision === confirmation.revision);

  useEffect(() => {
    if (hash === "#deployment") document.getElementById("deployment")?.scrollIntoView();
  }, [hash]);

  const submit = useMutation({
    mutationFn: ({ runId, revision, goal: followUp }: NonNullable<typeof confirmation>) =>
      api.requestDeployment(project, runId, revision, followUp),
    onSuccess: (saved) => {
      qc.setQueryData<Deployments>(queryKey, (old) => ({
        version: 1, ...old,
        requests: [saved, ...(old?.requests ?? []).filter((item) => item.run_id !== saved.run_id)],
      }));
      setConfirmation(null);
      setGoal("");
    },
    onSettled: () => { void qc.invalidateQueries({ queryKey }); },
  });

  return <section className="card deployment-panel" id="deployment" aria-labelledby="deployment-title">
    <h2 id="deployment-title">Deploy an accepted version</h2>
    <p className="small muted">Acceptance verifies the improvement. A deployment request still needs separate approval on the release host.</p>
    {data.isPending && <p role="status">Loading deployment records…</p>}
    {data.error && <p className="err small" role="status">Deployment records unavailable. {data.error.message}</p>}
    {(data.data || liveRevision) && <div className="deploy-grid">
      <div className="deploy-column">
        <article className="deploy-record">
          <h3>{liveRevision && !health.isError ? "Current deployed version" : "Version last confirmed live"}</h3>
          {liveRevision || current ? <>
            <code className="deploy-revision">{liveRevision ?? current.revision}</code>
            {health.data?.ok === true && !health.isError && <p className="small">Dashboard health endpoint responds.</p>}
            {current ? <>
              <p className="small">Passed activation checks · <time dateTime={current.updated_at}>{clock(current.updated_at)}</time></p>
              <Link className="link small" to={runEvidencePath(current.run_id)}>Open release evidence ↗</Link>
            </> : <p className="small muted">The server reports this revision. No matching activation health receipt is available.</p>}
          </> : <p className="small muted">No active release receipt is available. The live commit and its health are not yet confirmed here.</p>}
        </article>
        {data.data && <article className="deploy-record">
          <h3>Request a deployment</h3>
          {!candidate ? <p className="small muted">No independently accepted version is ready to request. Published drafts and runs still under review are not deployable.</p>
            : <form className="deploy-form" onSubmit={(event) => {
              event.preventDefault();
              if (goal.trim() && !data.isError) setConfirmation({ runId: candidate.run_id, revision: candidate.revision, goal: goal.trim() });
            }}>
              <label>Accepted version
                <select className="input" value={candidate.run_id} disabled={confirmation !== null}
                  onChange={(event) => setSelected(event.target.value)}>
                  {options.map((item) => <option key={item.run_id} value={item.run_id}>{item.run_id} · {item.revision.slice(0, 12)}</option>)}
                </select>
              </label>
              <code className="deploy-revision">{candidate.revision}</code>
              <Link className="link small" to={runEvidencePath(candidate.run_id)}>Open acceptance evidence ↗</Link>
              {!!candidate.accepted_checks?.length && <details className="small">
                <summary>Accepted checks ({candidate.accepted_checks.length})</summary>
                <ul>{candidate.accepted_checks.map((check) => <li key={check}><code>{check}</code></li>)}</ul>
              </details>}
              <label>Next improvement goal
                <textarea className="input area" required maxLength={1000} value={goal} disabled={confirmation !== null}
                  placeholder="What should the Lead verify or improve after activation?"
                  onChange={(event) => setGoal(event.target.value)} />
              </label>
              <p className="small muted">After activation, one bounded campaign will start from this exact revision.</p>
              {!confirmation ? <button className="btn" disabled={!goal.trim() || data.isError}>Review deployment request</button>
                : <div className="deploy-confirm" role="group" aria-label="Confirm deployment request">
                  <p className="small">Request host approval for <code>{confirmation.revision.slice(0, 12)}</code>? This does not change the live service.</p>
                  {!stillEligible && <p className="err small">The eligible version has changed. Review the current candidates before retrying.</p>}
                  <div className="row">
                    <button type="button" className="btn" disabled={!stillEligible || submit.isPending || data.isError}
                      onClick={() => submit.mutate(confirmation)}>Request host approval</button>
                    <button type="button" className="btn" disabled={submit.isPending} onClick={() => setConfirmation(null)}>Cancel</button>
                  </div>
                </div>}
            </form>}
          {submit.isPending && <p className="small" role="status">Saving request…</p>}
          {submit.error && <p className="err small" role="alert">{submit.error.message}</p>}
        </article>}
      </div>
      {data.data && <div className="deploy-column">
        <h3>Request history</h3>
        {!order.length && <p className="small muted">No deployment requests recorded.</p>}
        {order.slice(0, 6).map((request) => <DeploymentOutcome key={request.run_id} request={request} />)}
      </div>}
    </div>}
  </section>;
}
