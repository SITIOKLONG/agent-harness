import { useEffect, useRef } from "react";
import type { Ev } from "../types";
import { Pill } from "./Pill";

function itemContext(event: Ev): string | null {
  if (event.kind !== "work_item" && event.kind !== "handoff") return null;
  const item = event.data.work_item as {
    id: string; owner?: string; status: string; depends_on: string[];
  } | undefined;
  if (!item) return null;
  return [
    `${item.id} (${item.status})`,
    item.owner ?? "unassigned",
    item.depends_on.length ? `needs ${item.depends_on.join(", ")}` : "no prerequisites",
  ].join(" · ");
}

export function EventFeed({ events, height = 520 }: { events: Ev[]; height?: number }) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (ref.current) ref.current.scrollTop = 0;
  }, [events.length]);

  return (
    <div className="feed" ref={ref} style={{ maxHeight: height }}>
      {events.length === 0 && <div className="empty">waiting for events…</div>}
      {events.map((e, i) => (
        <div className="ev" key={e.id ?? `${e.ts}-${i}`}>
          <div className="ev-l">
            <Pill status={e.kind} />
            <div className="tm">{new Date(e.ts).toLocaleTimeString()}</div>
          </div>
          <div className="ev-r">
            <div className="who">{e.role || e.node || "system"}</div>
            <div className="msg">{e.message}</div>
            {itemContext(e) && <div className="muted">{itemContext(e)}</div>}
          </div>
        </div>
      ))}
    </div>
  );
}
