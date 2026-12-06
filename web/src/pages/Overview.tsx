import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "../api";
import { AgentsPanel } from "../components/AgentsPanel";
import { CampaignRoadmap } from "../components/CampaignRoadmap";
import { FleetGraph } from "../components/FleetGraph";
import { Pill } from "../components/Pill";
import { StatCards } from "../components/StatCards";

export default function Overview() {
  const stats = useQuery({ queryKey: ["stats"], queryFn: api.stats, refetchInterval: 5000 });
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const runs = useQuery({ queryKey: ["runs"], queryFn: () => api.runs(), refetchInterval: 5000 });
  const agents = useQuery({ queryKey: ["agents"], queryFn: api.agents, refetchInterval: 3000 });
  const projectNames = (projects.data ?? []).map((project) => project.name);
  const fleet = useQuery({
    queryKey: ["fleet-registry"], queryFn: api.fleet, refetchInterval: 5000,
  });
  const campaign = useQuery({
    queryKey: ["rsi"], queryFn: api.campaign,
    enabled: projectNames.includes("agent-harness"), refetchInterval: 2500,
  });
  const slots = agents.data?.slots ?? [];
  const working = (role: string) => slots.filter((s) => s.role === role && s.status === "working").length;
  const activeRuns = (project: string) =>
    (runs.data ?? []).filter(
      (run) => run.project === project && ["running", "queued", "waiting_approval"].includes(run.status),
    ).length;

  return (
    <>
      <section className="hero">
        <div>
          <div className="eyebrow">live fleet viewer</div>
          <h1>Agent harness</h1>
          <p className="muted hero-sub">
            A read-only view of independent project harnesses and their recorded coordination.
          </p>
        </div>
      </section>

      <section className="card fleet-topology">
        <div className="card-title">Fleet topology</div>
        <FleetGraph instances={fleet.data?.instances ?? []} status={
          fleet.isError ? "Registry unreachable · reconnecting automatically. Last successful snapshot, if available." :
          fleet.isPending ? "Reading the Fleet registry…" :
          !fleet.data.configured ? "Fleet registry is not configured on this server." :
          !fleet.data.instances.length ? "No installations in the Fleet registry." : undefined
        } />
      </section>

      <div className="sub-title">Local dashboard</div>
      <StatCards stats={stats.data} />
      {campaign.data && <section className="card">
        <CampaignRoadmap key={campaign.data.id} campaign={campaign.data} />
      </section>}

      <section className="card">
        <div className="card-title">
          Local execution capacity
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
