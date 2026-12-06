import { Link } from "react-router-dom";
import type { AgentsData } from "../types";

const LABEL: Record<string, string> = {
  lead: "Lead",
  strategist: "Strategist",
  builder: "Builders",
  red_team: "Red team",
  writer: "Writer",
};

export function AgentsPanel({
  data,
  runIds,
  scope = "shared",
}: {
  data?: AgentsData;
  /** When set, only agents assigned to one of these project run ids are shown. */
  runIds?: Set<string>;
  scope?: "shared" | "project";
}) {
  const roles = ["lead", "strategist", "builder", "red_team", "writer"];
  const inScope = (runId: string | null | undefined) =>
    runIds ? Boolean(runId && runIds.has(runId)) : true;
  const slots = (data?.slots ?? []).filter((slot) => inScope(slot.run_id));
  const recent = (data?.recent ?? []).filter((agent) => inScope(agent.run_id));
  const shared = scope === "shared";

  return (
    <div className="agents-wrap">
      {shared && (
        <p className="muted small shared-note">
          Model and worker capacity is <strong>shared</strong> across projects.
        </p>
      )}
      {!shared && (
        <p className="muted small shared-note">
            Logical role seats belong to this project. This roster shows their current assignments,
            drawn from shared model and worker capacity on this installation.
        </p>
      )}
      <div className="agents">
        {roles.map((role) => {
          const roleSlots = slots.filter((slot) => slot.role === role);
          const working = roleSlots.filter((slot) => slot.status === "working").length;
          const capacity = shared ? (data?.capacities?.[role] ?? roleSlots.length) : roleSlots.length;
          return (
            <div className="agent-role" key={role}>
              <div className="ar-head">
                <span>{LABEL[role] ?? role}</span>
                <span className="muted mono">
                  {shared && "shared · "}
                  {working}/{capacity || roleSlots.length} working
                </span>
              </div>
              <div className="chips">
                {roleSlots.map((slot) => (
                  <span className={`agent-chip ${slot.status}`} key={slot.name} title={slot.node || ""}>
                    <span className="dot" />
                    {slot.name}
                    <small>{slot.status}</small>
                  </span>
                ))}
                {roleSlots.length === 0 && (
                  <span className="muted small">
                    {shared ? "not deployed" : "no active agent for this project"}
                  </span>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {!shared && recent.length > 0 && (
        <div className="recent-agents">
          <div className="sub-title">recent project assignments</div>
          <div className="chips">
            {recent.slice(0, 16).map((agent) => (
              <Link
                className={`agent-chip ${agent.status}`}
                key={agent.id}
                to={`/r/${agent.run_id}`}
                title={`${agent.role} · ${agent.node || agent.run_id}`}
              >
                <span className="dot" />
                {agent.name}
                <small>{agent.role} · {agent.status}</small>
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
