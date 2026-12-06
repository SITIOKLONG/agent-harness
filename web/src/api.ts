import type { PolicyEvolution, LibraryPage, AgentsData, Manifest, CampaignRoadmap, RsiCampaign, QueueTask, SelfReviewStatus, Run, RunDetail, Stats } from "./types";
import type { DeploymentRequest, Deployments, Ev, FleetSnapshot } from "./types";
import { isHandoff } from "./handoffs.ts";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw new Error(await res.text());
  return (await res.json()) as T;
}

export const deploymentPath = (project: string, runId?: string) =>
  `/api/projects/${encodeURIComponent(project)}/deployment-requests${runId ? `/${encodeURIComponent(runId)}` : ""}`;

export class DeploymentApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function deploymentResponse<T>(response: Response): Promise<T> {
  if (response.ok) return response.json() as Promise<T>;
  const body = await response.json().catch(() => null);
  throw new DeploymentApiError(response.status, typeof body?.detail === "string"
    ? body.detail : `The deployment API returned HTTP ${response.status}.`);
}

export const api = {
  releaseHealth: (signal: AbortSignal) => fetch("/api/health", { signal, cache: "no-store" })
    .then((r) => json<{ ok: boolean; release_ref?: string | null }>(r)),
  deployments: (project: string, signal: AbortSignal) =>
    fetch(deploymentPath(project), { signal, cache: "no-store" }).then(deploymentResponse<Deployments>),
  requestDeployment: (project: string, runId: string, revision: string, followUpGoal?: string) =>
    fetch(deploymentPath(project), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ run_id: runId, revision, ...(followUpGoal ? { follow_up_goal: followUpGoal } : {}) }),
    }).then(deploymentResponse<DeploymentRequest>),
  evolution: (project: string, runId?: string) => fetch(`/api/projects/${encodeURIComponent(project)}/evolution${runId ? `?${new URLSearchParams({ run_id: runId })}` : ""}`)
    .then((r) => json<PolicyEvolution>(r)),
  rollbackPolicy: (project: string, id: number) =>
    fetch(`/api/projects/${encodeURIComponent(project)}/evolution/${id}/rollback`, { method: "POST" })
      .then((r) => json<unknown>(r)),

  fleet: ({ signal }: { signal: AbortSignal }) =>
    fetch("/api/fleet/registry", { signal, cache: "no-store" }).then((r) => json<FleetSnapshot>(r)),
  stats: () => fetch("/api/stats").then((r) => json<Stats>(r)),
  projects: () => fetch("/api/projects").then((r) => json<Manifest[]>(r)),
  runs: (project?: string) =>
    fetch(`/api/runs${project ? `?project=${encodeURIComponent(project)}` : ""}`).then(
      (r) => json<Run[]>(r),
    ),
  library: (project: string, view: string, q: string, offset: number, signal: AbortSignal) =>
    fetch(`/api/projects/${encodeURIComponent(project)}/library?${new URLSearchParams({ view, q, offset: String(offset) })}`,
      { signal }).then((r) => json<LibraryPage>(r)),
  lineage: (project: string) =>
    fetch(`/api/projects/${encodeURIComponent(project)}/lineage`).then((r) => json<Run[]>(r)),
  projectQueue: (project: string, signal: AbortSignal) =>
    fetch(`/api/projects/${encodeURIComponent(project)}/queue`, { signal, cache: "no-store" })
      .then((r) => json<QueueTask[]>(r)),
  enqueueTask: (project: string, goal: string, priority: number) =>
    fetch(`/api/projects/${encodeURIComponent(project)}/queue`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ goal, priority }),
    }).then((r) => json<{ id: number }>(r)),
  skipTask: (project: string, id: number) =>
    fetch(`/api/projects/${encodeURIComponent(project)}/queue/${id}/skip`, { method: "POST" })
      .then((r) => json<{ ok: boolean }>(r)),
  handoffs: (id: string) => fetch(`/api/runs/${id}/handoffs`).then((r) => json<Ev[]>(r)),
  /** Project-scoped handoffs, fetched only through runs with this exact project id. */
  projectHandoffs: async (project: string) => {
    return (await scopedHandoffs(project)).events;
  },
  /** Project-scoped event history used together with the live SSE stream. */
  projectEvents: async (project: string, perRun = 120) => {
    const runs = await api.lineage(project);
    const batches = await Promise.all(runs.map((run) => api.events(run.id, perRun)));
    return batches.flat().sort((a, b) => (a.id ?? 0) - (b.id ?? 0));
  },
  /** Fleet portfolio data: keep each project's handoffs in its own bucket. */
  allProjectHandoffs: (projects: string[]) =>
    Promise.all(
      projects.map(scopedHandoffs),
    ),
  run: (id: string) => fetch(`/api/runs/${id}`).then((r) => json<RunDetail>(r)),
  projectAgents: (name: string) => fetch(`/api/projects/${encodeURIComponent(name)}/agents`).then((r) => json<AgentsData>(r)),
  agents: () => fetch("/api/agents").then((r) => json<AgentsData>(r)),
  events: (runId?: string, limit = 200) =>
    fetch(`/api/events?limit=${limit}${runId ? `&run_id=${encodeURIComponent(runId)}` : ""}`).then(
      (r) => json<Ev[]>(r),
    ),
  start: (project: string, goal: string, parentId?: string) =>
    fetch("/api/runs", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ project, goal, parent_id: parentId || null }),
    }).then((r) => json<Run>(r)),
  selfReview: (project: string) => fetch(`/api/projects/${encodeURIComponent(project)}/self-review`, { cache: "no-store" })
    .then((r) => json<SelfReviewStatus>(r)),
  pauseSelfReview: (paused: boolean, project = "agent-harness") => fetch(`/api/projects/${encodeURIComponent(project)}/self-review`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ paused }),
  }).then((r) => json<SelfReviewStatus>(r)),
  triageSelfReview: (id: number, release: boolean, project = "agent-harness") => fetch(
    `/api/projects/${encodeURIComponent(project)}/self-review/findings/${id}/triage`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ release }),
    },
  ).then((r) => json<{ ok: boolean }>(r)),
  campaign: () => fetch("/api/rsi").then((r) => json<RsiCampaign | null>(r)),
  startCampaign: (goal: string, parentId?: string) => fetch("/api/rsi", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ goal, parent_id: parentId || null }),
  }).then((r) => json<RsiCampaign>(r)),
  stopCampaign: (id: string) => fetch(`/api/rsi/${id}/stop`, { method: "POST" })
    .then((r) => json<RsiCampaign>(r)),
  roadmap: (id: string) => fetch(`/api/rsi/${id}/roadmap`)
    .then((r) => json<CampaignRoadmap | null>(r)),
  reviewMilestone: (id: string, key: string, action: "accept" | "retry", reason: string) =>
    fetch(`/api/rsi/${id}/roadmap/${key}/review`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ action, reason }),
    }).then((r) => json<unknown>(r)),
  resumeCampaign: (id: string) => fetch(`/api/rsi/${id}/resume`, { method: "POST" })
    .then((r) => json<RsiCampaign>(r)),
  steer: (id: string, text: string) =>
    fetch(`/api/runs/${id}/steer`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ text }),
    }).then((r) => json<{ ok: boolean }>(r)),
  approve: (id: string, approved: boolean) =>
    fetch(`/api/runs/${id}/approve`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ approved }),
    }).then((r) => json<{ status: string }>(r)),
};

async function scopedHandoffs(project: string) {
  const runs = await api.lineage(project);
  const batches = await Promise.all(
    runs.map(async (run) => ({ run, events: await api.handoffs(run.id) })),
  );
  const events: Ev[] = [];
  const mismatches: {
    eventId: Ev["id"]; expectedRun: string; eventRun: string; lineageProject: string;
  }[] = [];
  for (const batch of batches) {
    for (const event of batch.events) {
      if (!isHandoff(event)) continue;
      if (batch.run.project !== project || event.run_id !== batch.run.id) {
        mismatches.push({
          eventId: event.id, expectedRun: batch.run.id, eventRun: event.run_id,
          lineageProject: batch.run.project,
        });
      } else {
        events.push(event);
      }
    }
  }
  return { project, events, mismatches };
}
