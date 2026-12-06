import type { AgentsData, Manifest, Run, RunDetail, Stats } from "./types";
import type { Ev } from "./types";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw new Error(await res.text());
  return (await res.json()) as T;
}

export const api = {
  stats: () => fetch("/api/stats").then((r) => json<Stats>(r)),
  projects: () => fetch("/api/projects").then((r) => json<Manifest[]>(r)),
  runs: (project?: string) =>
    fetch(`/api/runs${project ? `?project=${encodeURIComponent(project)}` : ""}`).then(
      (r) => json<Run[]>(r),
    ),
  run: (id: string) => fetch(`/api/runs/${id}`).then((r) => json<RunDetail>(r)),
  agents: () => fetch("/api/agents").then((r) => json<AgentsData>(r)),
  events: (runId?: string, limit = 200) =>
    fetch(`/api/events?limit=${limit}${runId ? `&run_id=${encodeURIComponent(runId)}` : ""}`).then(
      (r) => json<Ev[]>(r),
    ),
  start: (project: string, goal: string) =>
    fetch("/api/runs", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ project, goal }),
    }).then((r) => json<Run>(r)),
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
