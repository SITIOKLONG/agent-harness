import { useEffect, useRef, useState } from "react";
import type { Ev } from "./types";

/** Subscribe to /api/stream and keep the last N events in state. */
export function useEventStream(runId?: string, onEvent?: (ev: Ev) => void) {
  const [events, setEvents] = useState<Ev[]>([]);
  const [connected, setConnected] = useState(false);
  const cb = useRef(onEvent);
  cb.current = onEvent;

  useEffect(() => {
    const url = runId ? `/api/stream?run_id=${encodeURIComponent(runId)}` : "/api/stream";
    const es = new EventSource(url);
    es.addEventListener("open", () => setConnected(true));
    es.addEventListener("hello", () => setConnected(true));
    es.addEventListener("event", (e) => {
      try {
        const ev = JSON.parse((e as MessageEvent).data) as Ev;
        setEvents((prev) => [...prev.slice(-499), ev]);
        cb.current?.(ev);
      } catch {
        /* ignore malformed frame */
      }
    });
    es.addEventListener("error", () => setConnected(false));
    return () => es.close();
  }, [runId]);

  return { events, connected };
}

/** Merge persisted history with the live SSE buffer, de-duplicated by id. */
export function mergeEvents(history: Ev[], live: Ev[]): Ev[] {
  const map = new Map<string, Ev>();
  for (const e of [...history, ...live]) {
    const key = e.id != null ? `id:${e.id}` : `${e.ts}:${e.role}:${e.message}`;
    map.set(key, e);
  }
  return [...map.values()].sort((a, b) => (a.id ?? 0) - (b.id ?? 0));
}
