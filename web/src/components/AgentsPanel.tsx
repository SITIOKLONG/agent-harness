import type { AgentsData } from "../types";

const LABEL: Record<string, string> = {
  strategist: "Strategist",
  builder: "Builders",
  red_team: "Red team",
  writer: "Writer",
};

export function AgentsPanel({ data }: { data?: AgentsData }) {
  const roles = ["strategist", "builder", "red_team", "writer"];
  return (
    <div className="agents">
      {roles.map((role) => {
        const slots = (data?.slots ?? []).filter((s) => s.role === role);
        const working = slots.filter((s) => s.status === "working").length;
        return (
          <div className="agent-role" key={role}>
            <div className="ar-head">
              <span>{LABEL[role] ?? role}</span>
              <span className="muted mono">
                {working}/{slots.length || data?.capacities?.[role] || 0} working
              </span>
            </div>
            <div className="chips">
              {slots.map((s) => (
                <span className={`agent-chip ${s.status}`} key={s.name} title={s.node || ""}>
                  <span className="dot" />
                  {s.name}
                  <small>{s.status}</small>
                </span>
              ))}
              {slots.length === 0 && <span className="muted small">not deployed</span>}
            </div>
          </div>
        );
      })}
    </div>
  );
}
