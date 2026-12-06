import type { PolicyEvolution, LibraryPage, AgentsData, Manifest, CampaignRoadmap, RsiCampaign, QueueTask, SelfReviewStatus, Run, RunDetail, Stats } from "./types";
import type { DeploymentRequest, Deployments, Ev, FleetSnapshot } from "./types";
import { isHandoff } from "./handoffs.ts";

const activeRunStatuses = new Set(["running", "queued", "waiting_approval"]);

function runUpdatedAt(value: string): number {
  // The database can serialize UTC timestamps without an offset.
  const utc = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}Z`;
  // Date.parse keeps milliseconds, but database timestamps can include microseconds.
  const subMillisecond = /:\d{2}\.\d{3}(\d+)(?:Z|[+-]\d{2}:?\d{2})$/i.exec(utc)?.[1];
  return Date.parse(utc) + (subMillisecond ? Number(`0.${subMillisecond}`) : 0);
}

function projectFeedRuns(project: string, runs: Run[]): Run[] {
  const active: Run[] = [];
  const terminal: { run: Run; updatedAt: number }[] = [];
  for (const run of runs) {
    if (run.project !== project) continue;
    if (activeRunStatuses.has(run.status)) active.push(run);
    else {
      const updatedAt = runUpdatedAt(run.updated_at);
      terminal.push({ run, updatedAt: Number.isNaN(updatedAt) ? -Infinity : updatedAt });
    }
  }
  terminal.sort((a, b) => {
    if (a.updatedAt !== b.updatedAt) return b.updatedAt - a.updatedAt;
    return a.run.id < b.run.id ? -1 : a.run.id > b.run.id ? 1 : 0;
  });
  return [...active, ...terminal.slice(0, 3).map(({ run }) => run)];
}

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
  /** Project feed handoffs from active and recent terminal runs. */
  projectHandoffs: async (project: string) => {
    const runs = projectFeedRuns(project, await api.lineage(project));
    return (await scopedHandoffs(project, runs)).events;
  },
  /** Project feed events used together with the live SSE stream. */
  projectEvents: async (project: string, perRun = 120) => {
    const runs = projectFeedRuns(project, await api.lineage(project));
    const batches = await Promise.all(runs.map(async (run) =>
      (await api.events(run.id, perRun)).filter((event) => event.run_id === run.id),
    ));
    return batches.flat().sort((a, b) => (a.id ?? 0) - (b.id ?? 0));
  },
  /** Fleet portfolio data: keep each project's handoffs in its own bucket. */
  allProjectHandoffs: (projects: string[]) =>
    Promise.all(
      projects.map((project) => scopedHandoffs(project)),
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

async function scopedHandoffs(project: string, selectedRuns?: Run[]) {
  const runs = selectedRuns ?? await api.lineage(project);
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
