import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo } from "react";
import { Link } from "react-router-dom";
import { api } from "../api";
import { mergeEvents, useEventStream } from "../hooks";
import type { AgentsData, Run } from "../types";
import { AgentsPanel } from "./AgentsPanel";
import { EventFeed } from "./EventFeed";
import { HandoffTopology } from "./HandoffTopology";
import { Pill } from "./Pill";

const ACTIVE = new Set(["running", "queued", "waiting_approval"]);

export function ProjectSwarm({
  project,
  runs,
  agents,
}: {
  project: string;
  runs: Run[];
  agents?: AgentsData;
}) {
  const qc = useQueryClient();
  const runIds = useMemo(() => new Set(runs.map((run) => run.id)), [runs]);
  const activeRuns = runs.filter((run) => ACTIVE.has(run.status));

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

  const { events: live, connected, status } = useEventStream(undefined, (event) => {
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

  return (
    <>
      <nav className="swarm-jumps" aria-label={`${project} swarm sections`}>
        <a href="#roster">roster</a>
        <a href="#active-runs">active runs</a>
        <a href="#topology">topology</a>
        <a href="#live-messages">live messages</a>
      </nav>

      <div className="grid two swarm-top">
        <section className="card" id="roster" aria-labelledby="roster-title">
          <div className="card-title" id="roster-title">
            <span>Project roster</span>
            <span className="muted mono">{project}</span>
          </div>
          <AgentsPanel data={agents} runIds={runIds} scope="project" />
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
                No active runs for {project}. Start one below or open a recent run in the tree.
              </div>
            )}
          </div>
        </section>
      </div>

      <HandoffTopology
        id="topology"
        project={project}
        title="Swarm topology"
        streamStatus={status}
        events={projectHandoffs}
        loading={handoffs.isLoading}
        error={handoffs.error ? String(handoffs.error) : undefined}
      />

      <section className="card" id="live-messages" aria-labelledby="live-messages-title">
        <div className="card-title" id="live-messages-title">
          <span>Live messages</span>
          <span className={connected ? "live on" : "live"}>
            {connected ? `${project} streaming` : "offline"}
          </span>
        </div>
        <EventFeed events={[...projectLive].slice(-120).reverse()} height={300} />
      </section>
    </>
  );
}
