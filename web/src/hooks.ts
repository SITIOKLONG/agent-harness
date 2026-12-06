import { useEffect, useRef, useState } from "react";
import type { Ev } from "./types";

export type StreamStatus = "Connecting" | "Connected" | "Reconnecting";

/** Subscribe to /api/stream and keep the last N events in state. */
export function useEventStream(runId?: string, onEvent?: (ev: Ev) => void) {
  const [events, setEvents] = useState<Ev[]>([]);
  const [status, setStatus] = useState<StreamStatus>("Connecting");
  const cb = useRef(onEvent);
  cb.current = onEvent;

  useEffect(() => {
    const url = runId ? `/api/stream?run_id=${encodeURIComponent(runId)}` : "/api/stream";
    const es = new EventSource(url);
    let active = true;
    const opened = () => { if (active) setStatus("Connected"); };
    es.addEventListener("open", opened);
    es.addEventListener("hello", opened);
    es.addEventListener("event", (e) => {
      if (!active) return;
      try {
        const ev = JSON.parse((e as MessageEvent).data) as Ev;
        setEvents((prev) => [...prev.slice(-499), ev]);
        cb.current?.(ev);
      } catch {
        /* ignore malformed frame */
      }
    });
    es.addEventListener("error", () => { if (active) setStatus("Reconnecting"); });
    return () => {
      active = false;
      es.close();
    };
  }, [runId]);

  return { events, connected: status === "Connected", status };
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
