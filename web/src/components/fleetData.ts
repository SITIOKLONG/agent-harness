import type { ProjectProgress } from "./portfolioData";
import type { AgentSlot, Ev, Manifest, Run } from "../types";

export type FleetInstance = {
  instance_id: string;
  projects?: ProjectProgress[];
  label?: string;
  project_aliases?: Record<string, string>;
  dashboard_url: string;
  status: "online" | "offline" | "disabled";
  activity?: Ev[];
  handoffs?: (Ev & { project?: string })[];
  active_runs?: Pick<Run, "id" | "goal" | "status">[];
  work_orders?: { run_id: string; id: string; summary?: string | null; owner: string | null; status: string }[];
  slots?: AgentSlot[];
  capacities?: Record<string, number>;
  local?: boolean;
};

export type FleetSnapshot = { configured: boolean; instances: FleetInstance[] };

export const ACTIVE = new Set(["running", "queued", "waiting_approval"]);

export async function readFleet({ signal }: { signal: AbortSignal }): Promise<FleetSnapshot> {
  const response = await fetch("/api/fleet/registry", { signal });
  if (response.status === 404) return { configured: false, instances: [] };
  if (!response.ok) throw new Error(`Fleet registry returned HTTP ${response.status}`);
  const result = await response.json() as FleetSnapshot;
  if (!Array.isArray(result.instances)) throw new Error("Invalid Fleet snapshot");
  return result;
}

export function isFleetHandoff(ev: Ev): boolean {
  return ev.kind === "handoff" && !!ev.data;
}

export function eventTime(ts: string) {
  return Date.parse(/[zZ]$|[+-]\d\d:\d\d$/.test(ts) ? ts : `${ts}Z`) || 0;
}

export function eventKey(ev: Ev) {
  return JSON.stringify([ev.run_id, ev.id ?? [ev.ts, ev.node, ev.role, ev.kind, ev.message]]);
}

export function mergeFleetEvents(events: Ev[]) {
  return [...new Map(events.map((ev) => [eventKey(ev), ev])).values()]
    .sort((left, right) => eventTime(right.ts) - eventTime(left.ts) || (right.id ?? 0) - (left.id ?? 0));
}

/** Single-daemon compatibility. An event or slot without a known run owner stays unassigned. */
export function localInstances(projects: Manifest[], runs: Run[], slots: AgentSlot[], events: Ev[]): FleetInstance[] {
  const runOwner = new Map(runs.map(({ id, project }) => [id, project]));
  return projects.filter(({ enabled }) => enabled).map((project) => {
    const projectEvents = events.filter(({ run_id }) => runOwner.get(run_id) === project.name);
    return {
      instance_id: `local:${project.name}`, label: project.name,
      dashboard_url: new URL(`/p/${encodeURIComponent(project.name)}`, window.location.origin).href,
      active_runs: runs.filter((run) => run.project === project.name && ACTIVE.has(run.status)),
      slots: slots.filter((slot) => slot.project ? slot.project === project.name : slot.run_id && runOwner.get(slot.run_id) === project.name),
      activity: projectEvents, handoffs: projectEvents.filter(isFleetHandoff),
      local: true, status: "online",
    };
  });
}

export function short(text: string, limit = 110): string {
  const plain = text.replace(/^\s*```[^\n]*$/gm, "").replace(/[`*]/g, "").replace(/\s+/g, " ").trim();
  return plain.length > limit ? `${plain.slice(0, limit - 1)}…` : plain;
}

export function runUrl(instance: FleetInstance, id: string): string | undefined {
  try {
    const base = new URL(instance.dashboard_url, window.location.origin);
    if (!["http:", "https:"].includes(base.protocol)) return undefined;
    return new URL(instance.local ? `/r/${encodeURIComponent(id)}` : `r/${encodeURIComponent(id)}`, base).href;
  } catch {
    return undefined;
  }
}

export function formatClock(value: string) {
  const timestamp = eventTime(value);
  return timestamp ? new Date(timestamp).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "—";
}
