export interface ProjectProgress {
  name: string;
  enabled: boolean;
  description: string;
  active_runs: { id: string; goal: string; status: string; stage: string | null }[];
  active_run_count?: number;
  pending_tasks: number;
  blocked_tasks: number;
  working_seats: number;
  last_result: { id: string; status: string; updated_at: string } | null;
  campaign: { status: string; goal: string; iteration: number; accepted: number; total: number; note: string } | null;
}

export type Portfolio = { instance_id: string; projects: ProjectProgress[] };
export type ProjectState = "Active" | "Approval needed" | "Blocked" | "Queued" | "Idle" | "Disabled";
export type ProjectEntry = { project: ProjectProgress; instance: string; base?: string; teamPath?: string; displayName?: string };

export async function readPortfolio({ signal }: { signal: AbortSignal }): Promise<Portfolio> {
  const response = await fetch("/api/portfolio", { signal, cache: "no-store" });
  if (!response.ok) throw new Error(`Project status returned HTTP ${response.status}`);
  return response.json();
}

export function stateOf(p: ProjectProgress): ProjectState {
  if (p.active_runs.some(r => r.status === "waiting_approval")) return "Approval needed";
  if (p.active_runs.some(r => r.status === "running")) return "Active";
  if (p.active_runs.length) return "Queued";
  if (!p.enabled) return "Disabled";
  if (p.blocked_tasks || p.campaign?.status === "paused") return "Blocked";
  if (p.pending_tasks) return "Queued";
  return "Idle";
}

export function needsAttention(p: ProjectProgress): boolean {
  return stateOf(p) === "Approval needed" || stateOf(p) === "Blocked" || p.blocked_tasks > 0;
}

export function remoteBase(raw: string): string | undefined {
  try {
    const url = new URL(raw);
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return undefined;
    return url.href.replace(/\/?$/, "/");
  } catch {
    return undefined;
  }
}

export function runGoal(goal: string) {
  const milestone = goal.match(/^Milestone:\s*(.+)$/m);
  return milestone?.[1] || goal;
}


export function stageName(value: string | null): string {
  if (!value) return "Starting";
  if (value.startsWith("build#") || value === "cooperate") return "Building";
  if (value.startsWith("red_team")) return "Red team review";
  if (value.startsWith("strategize") || value.startsWith("lead:plan")) return "Planning";
  if (value.startsWith("verify:")) {
    const tier = value.slice(7).split("#")[0];
    return tier.charAt(0).toUpperCase() + tier.slice(1) + " verification";
  }
  if (value === "waiting_approval") return "Awaiting approval";
  return value.replaceAll("_", " ");
}


export function teamPath(instance: string, project: string) {
  return `/teams/${encodeURIComponent(instance)}/${encodeURIComponent(project)}`;
}
