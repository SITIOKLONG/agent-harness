import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { mergeEvents, useEventStream } from "../hooks";
import type { AgentsData, Run } from "../types";
import { AgentsPanel } from "./AgentsPanel";
import { EventFeed } from "./EventFeed";
import { FleetGraph } from "./FleetGraph";
import { isFleetHandoff, short } from "./fleetData";
import { Pill } from "./Pill";

const ACTIVE = new Set(["running", "queued", "waiting_approval"]);

export function ProjectSwarm({
  project,
  enabled,
  runs,
  agents,
}: {
  project: string;
  enabled?: boolean;
  runs: Run[];
  agents?: AgentsData;
}) {
  const qc = useQueryClient();
  const scopedRuns = useMemo(() => runs.filter((run) => run.project === project), [project, runs]);
  const runIds = useMemo(() => new Set(scopedRuns.map((run) => run.id)), [scopedRuns]);
  const activeRuns = scopedRuns.filter((run) => ACTIVE.has(run.status));

  const handoffs = useQuery({
    queryKey: ["project-handoffs", project],
    queryFn: async () => ({ project, events: await api.projectHandoffs(project) }),
    refetchInterval: 4000,
  });
  const history = useQuery({
    queryKey: ["project-events", project],
    queryFn: async () => ({ project, events: await api.projectEvents(project) }),
    refetchInterval: 10000,
  });

  const { events: live, connected } = useEventStream(undefined, (event) => {
    if (!runIds.has(event.run_id)) return;
    // Run lifecycle frames don't carry structured run status. Refetch only
    // this project's lineage instead of interpreting the display message.
    if (event.role === "orchestrator" && !event.node &&
        (event.kind === "status" || event.kind === "error")) {
      qc.invalidateQueries({ queryKey: ["runs", project], exact: true });
    }
    qc.invalidateQueries({ queryKey: ["project-handoffs", project] });
    qc.invalidateQueries({ queryKey: ["project-events", project] });
  });

  // A response is only rendered when it carries this exact project id. That
  // keeps a late refresh from a previous project out of the new project view.
  const projectHandoffs = handoffs.data?.project === project ? handoffs.data.events : [];
  const projectHistory = history.data?.project === project ? history.data.events : [];
  const projectLive = mergeEvents(
    projectHistory,
    live.filter((event) => runIds.has(event.run_id)),
  );
  const slots = agents?.slots ?? [];
  const owned = enabled ? slots.filter(slot => slot.project === project) : [];
  const selectedHandoffs = enabled ? mergeEvents(
    projectHandoffs.filter((event) => runIds.has(event.run_id)),
    live.filter((event) => runIds.has(event.run_id) && isFleetHandoff(event)),
  ) : [];
  const graphStatus = enabled === undefined ? "Loading project details…" : enabled === false
    ? "This project is disabled."
    : handoffs.isError ? "Recorded handoffs are temporarily unavailable."
      : connected ? "Live project team · assignments update automatically."
        : "Stream reconnecting. Showing the latest recorded project snapshot.";
  const assignment = enabled ? activeRuns[0] : undefined;

  return (
    <>
      <div className="fleet-page fleet-project-graph">
        {assignment && <div className="project-current-work" aria-label="Current project work">
          <code>Current work</code>
          <Link className="link" to={`/r/${encodeURIComponent(assignment.id)}`}>
            {short(assignment.goal || assignment.id, 180)} ↗
          </Link>
        </div>}
        <FleetGraph title="Fleet topology" sectionId="fleet-topology" status={graphStatus}
          showOrder={false}
          instances={enabled === undefined ? [] : [{
            instance_id: `local:${project}`, label: project, local: true,
            dashboard_url: `/p/${encodeURIComponent(project)}`, status: enabled ? "online" : "disabled",
            active_runs: enabled ? activeRuns : [], slots: owned, handoffs: selectedHandoffs,
          }]} />
      </div>

      {enabled && <details className="project-swarm-details">
      <summary>Roster, active runs, and recent messages</summary>
      <div className="grid two swarm-top">
        <section className="card" id="roster" aria-labelledby="roster-title">
          <div className="card-title" id="roster-title">
            <span>Project roster</span>
            <span className="muted mono">{project}</span>
          </div>
          <AgentsPanel data={agents} scope="project" />
        </section>

        <section className="card" id="active-runs" aria-labelledby="active-runs-title">
          <div className="card-title" id="active-runs-title">
            <span>Active runs</span>
            <span className="muted mono">{activeRuns.length} live</span>
          </div>
          <div className="project-active-runs">
            {activeRuns.map((run) => (
              <Link className="run-row" to={`/r/${run.id}`} key={run.id}>
                <div className="rr-top">
                  <span className="mono">{run.id}</span>
                  <Pill status={run.status} />
                </div>
                <div className="rr-goal">{run.goal || "(no goal)"}</div>
                <div className="rr-time muted">
                  {new Date(run.updated_at).toLocaleTimeString()}
                </div>
              </Link>
            ))}
            {!activeRuns.length && (
              <div className="empty" role="status">
                No active runs for {project}. Open Work to start a run or browse its history.
              </div>
            )}
          </div>
        </section>
      </div>

      <section className="card" id="live-messages" aria-labelledby="live-messages-title">
        <div className="card-title" id="live-messages-title">
          <span>Live messages</span>
          <span className={connected ? "live on" : "live"}>
            {connected ? `${project} streaming` : "offline"}
          </span>
        </div>
        <EventFeed events={[...projectLive].slice(-120).reverse()} height={300} />
      </section>
      </details>}
    </>
  );
}
