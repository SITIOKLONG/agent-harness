import type { Stats } from "../types";

const items: { key: keyof Stats; label: string }[] = [
  { key: "runs", label: "Runs" },
  { key: "running", label: "Running" },
  { key: "merged", label: "Merged" },
  { key: "blocked", label: "Blocked" },
  { key: "events_today", label: "Events today" },
  { key: "workers_online", label: "Shared workers" },
];

export function StatCards({ stats }: { stats?: Stats }) {
  return (
    <div className="grid stats">
      {items.map((it) => (
        <div className="card stat" key={it.key}>
          <div className="v">{stats ? String(stats[it.key] ?? 0) : "—"}</div>
          <div className="l">{it.label}</div>
        </div>
      ))}
    </div>
  );
}
