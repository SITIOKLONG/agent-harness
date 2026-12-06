import type { Ev } from "./types";

export type HandoffEdge = {
  id: string;
  from: string;
  to: string;
  count: number;
  latest: Ev;
  messages: Ev[];
};

/** Stable numeric ordering for persisted events, with a timestamp fallback. */
export function eventOrder(ev: Ev): number {
  if (typeof ev.id === "number") return ev.id;
  const ts = Date.parse(ev.ts);
  return Number.isNaN(ts) ? 0 : ts;
}

export function isHandoff(ev: Ev): boolean {
  return (
    ev.kind === "handoff" &&
    typeof ev.data?.from_agent === "string" &&
    typeof ev.data?.to_agent === "string"
  );
}

/**
 * Aggregate a single project's handoff snapshot into directed routes.
 *
 * Callers must pass events that already belong to the selected project. The
 * count and latest preview intentionally come from the same snapshot so the
 * topology cannot show a fresh count beside a stale message.
 */
export function aggregateHandoffs(events: Ev[]): HandoffEdge[] {
  const edges = new Map<string, HandoffEdge>();
  for (const ev of events) {
    if (!isHandoff(ev)) continue;
    const from = String(ev.data.from_agent);
    const to = String(ev.data.to_agent);
    const id = JSON.stringify([from, to]);
    let edge = edges.get(id);
    if (!edge) {
      edge = { id, from, to, count: 0, latest: ev, messages: [] };
      edges.set(id, edge);
    }
    edge.count += 1;
    edge.messages.push(ev);
    if (eventOrder(ev) >= eventOrder(edge.latest)) edge.latest = ev;
  }
  for (const edge of edges.values()) {
    edge.messages.sort((a, b) => eventOrder(a) - eventOrder(b));
  }
  return [...edges.values()].sort((a, b) => {
    const delta = eventOrder(b.latest) - eventOrder(a.latest);
    return delta !== 0 ? delta : a.id.localeCompare(b.id);
  });
}

export function preview(text: string, max = 120): string {
  const oneLine = (text || "").replace(/\s+/g, " ").trim();
  if (!oneLine) return "(no message text)";
  return oneLine.length > max ? `${oneLine.slice(0, max - 1)}…` : oneLine;
}
