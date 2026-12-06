import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { AgentsPanel } from "../components/AgentsPanel";
import { CampaignRoadmap } from "../components/CampaignRoadmap";
import { EventFeed } from "../components/EventFeed";
import { FleetGraph } from "../components/FleetGraph";
import { HandoffTopology } from "../components/HandoffTopology";
import { Pill } from "../components/Pill";
import { StatCards } from "../components/StatCards";
import { mergeEvents, useEventStream } from "../hooks";

export default function Overview() {
  const qc = useQueryClient();
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats, refetchInterval: 5000 });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const runs = useQuery({ queryKey: ["runs"], queryFn: () => api.runs(), refetchInterval: 5000 });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 3000 });
  const projectNames = (projects.data ?? []).map((project) => project.name);
  const projectKey = projectNames.join("|");
  const fleetHandoffs = useQuery({
    queryKey: ["project-handoffs", "fleet", projectKey],
    queryFn: () => api.allProjectHandoffs(projectNames),
    enabled: projectNames.length > 0,
    refetchInterval: 5000,
  });
  const campaign = useQuery({
    queryKey: ["rsi"], queryFn: api.campaign,
    enabled: projectNames.includes("agent-harness"), refetchInterval: 2500,
  });
  const slots = agents.data?.slots ?? [];
  const working = (role: string) => slots.filter((s) => s.role === role && s.status === "working").length;
  const count = (role: string) => slots.filter((s) => s.role === role).length;
  const activeRuns = (project: string) =>
    (runs.data ?? []).filter(
      (run) => run.project === project && ["running", "queued", "waiting_approval"].includes(run.status),
    ).length;

  const { events, connected } = useEventStream(undefined, () => {
    qc.invalidateQueries({ queryKey: ["stats"] });
    qc.invalidateQueries({ queryKey: ["runs"] });
    qc.invalidateQueries({ queryKey: ["project-handoffs"] });
  });
  const history = useQuery({
    queryKey: ["events"],
    queryFn: () => api.events(undefined, 300),
    refetchInterval: 15000,
  });
  const stream = mergeEvents(history.data ?? [], events);

  return (
    <>
      <section className="hero">
        <div>
          <div className="eyebrow">live fleet viewer</div>
          <h1>Agent harness</h1>
          <p className="muted hero-sub">
            Verifier-gated, multi-role agent loop. Every node is a real run; the verifier is the
            only judge.
          </p>
        </div>
        <div className="hero-right">
          <span className={connected ? "live on" : "live"}>{connected ? "live" : "offline"}</span>
          <div className="big">
            {stats.data?.runs ?? "—"}
            <small>runs</small>
          </div>
        </div>
      </section>

      <StatCards stats={stats.data} />

      <div className="grid two">
        <section className="card">
          <div className="card-title">
            Fleet topology
            <span className="muted mono">shared capacity</span>
          </div>
          <FleetGraph
            running={stats.data?.running ?? 0}
            merged={stats.data?.merged ?? 0}
            blocked={stats.data?.blocked ?? 0}
            buildersWorking={working("builder")}
            builderSlots={count("builder") || 3}
            redWorking={working("red_team")}
            redSlots={count("red_team") || 3}
          />
          {campaign.data && <CampaignRoadmap key={campaign.data.id} campaign={campaign.data} />}
          <div className="fleet-handoffs" aria-label="Live handoffs by project">
            <div className="sub-title">Live project handoffs</div>
            {fleetHandoffs.isLoading && (
              <div className="empty" role="status">loading project handoffs…</div>
            )}
            {!fleetHandoffs.isLoading && !projectNames.length && (
              <div className="empty" role="status">No projects registered yet.</div>
            )}
            {(fleetHandoffs.data ?? []).map(({ project, events, mismatches }) => (
              <HandoffTopology
                key={project}
                project={project}
                title={`${project} swarm`}
                events={events}
                error={mismatches.length ? `Excluded misattributed handoffs: ${mismatches.map(
                  ({ eventId, expectedRun, eventRun, lineageProject }) =>
                    `event ${eventId ?? "unknown"} (run ${eventRun}, requested ${expectedRun} from ${lineageProject})`,
                ).join(", ")}` : undefined}
                embedded
              />
            ))}
          </div>
        </section>
        <section className="card">
          <div className="card-title">
            Message stream
            <span className={connected ? "live on" : "live"}>{connected ? "streaming" : "offline"}</span>
          </div>
          <EventFeed events={[...stream].slice(-120).reverse()} />
        </section>
      </div>

      <section className="card">
        <div className="card-title">
          Agents
          <span className="muted mono">
            shared pool · {working("builder") + working("red_team") + working("strategist") + working("writer")} working
          </span>
        </div>
        <AgentsPanel data={agents.data} />
      </section>

      <div className="grid two">
        <section className="card">
          <div className="card-title">Projects</div>
          <div className="projects">
            {(projects.data ?? []).map((p) => (
              <div className="project" key={p.name}>
                <Link to={`/p/${p.name}`} className="p-main">
                  <div className="p-top">
                    <span className="p-name">{p.name}</span>
                    <Pill status={p.enabled ? "enabled" : "disabled"} />
                  </div>
                  <div className="p-desc">{p.description || "no description"}</div>
                  <div className="p-meta">
                    <span>{p.backend}</span>
                    <span>{p.worktree}</span>
                    <span>{p.tiers.join(" / ")}</span>
                    <span>{activeRuns(p.name)} active</span>
                  </div>
                </Link>
                <div className="p-links">
                  <Link to={`/p/${p.name}#roster`}>roster</Link>
                  <Link to={`/p/${p.name}#active-runs`}>active runs</Link>
                  <Link to={`/p/${p.name}#live-messages`}>live messages</Link>
                </div>
              </div>
            ))}
            {projects.isLoading && <div className="empty">loading…</div>}
          </div>
        </section>

        <section className="card">
          <div className="card-title">Recent runs</div>
          <table className="table">
            <thead>
              <tr>
                <th>run</th>
                <th>project</th>
                <th>status</th>
                <th>when</th>
              </tr>
            </thead>
            <tbody>
              {(runs.data ?? []).slice(0, 12).map((r) => (
                <tr key={r.id}>
                  <td>
                    <Link className="mono link" to={`/r/${r.id}`}>{r.id}</Link>
                  </td>
                  <td>{r.project}</td>
                  <td><Pill status={r.status} /></td>
                  <td className="muted">{new Date(r.created_at).toLocaleTimeString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!runs.data?.length && <div className="empty">no runs yet — open a project and start one.</div>}
        </section>
      </div>
    </>
  );
}
