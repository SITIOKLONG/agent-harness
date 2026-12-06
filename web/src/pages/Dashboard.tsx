import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { readFleet } from "../components/fleetData";
import { needsAttention, readPortfolio, remoteBase, runGoal, stageName, stateOf, teamPath } from "../components/portfolioData";
import type { ProjectEntry } from "../components/portfolioData";
import "../components/fleet.css";
import "./dashboard.css";

const filters = ["All", "Active", "Needs attention"] as const;

function Destination({ entry, path, children, className }: {
  entry: ProjectEntry; path: string; children: ReactNode; className?: string;
}) {
  if (entry.teamPath && (path === `p/${encodeURIComponent(entry.project.name)}` || path.endsWith("#fleet-topology"))) {
    return <Link className={className} to={entry.teamPath + (path.includes("#") ? "#fleet-topology" : "")}>{children}</Link>;
  }
  return entry.base
    ? <a className={className} href={new URL(path, entry.base).href}>{children}</a>
    : <Link className={className} to={`/${path}`}>{children}</Link>;
}

function ProjectCard({ entry }: { entry: ProjectEntry }) {
  const p = entry.project;
  const state = stateOf(p);
  const route = `p/${encodeURIComponent(p.name)}`;
  const campaign = p.campaign;
  const headline = p.active_runs[0];
  const total = campaign?.total ?? 0;
  const accepted = campaign?.accepted ?? 0;
  return <article className="portfolio-card" data-state={state}>
    <header>
      <div>{entry.instance && <small className="installation">{entry.instance}</small>}
        <h2><Destination entry={entry} path={route}>{entry.displayName || p.name}</Destination></h2></div>
      <span className="project-state">{state}</span>
    </header>
    <div className="project-focus">
      {headline ? <><span className="project-label">Current work</span><p>{runGoal(headline.goal) || "Run awaiting assignment"}</p></>
        : campaign?.status === "paused" ? <><span className="project-label">Lead decision</span><p>{campaign.note || campaign.goal}</p></>
        : <p className="project-description">{p.description}</p>}
    </div>
    {total > 0 && <div className="roadmap-progress">
      <div><span>Milestones accepted</span><strong>{accepted} / {total}</strong></div>
      <progress max={total} value={accepted} aria-label={`${p.name} accepted milestones`} />
    </div>}
    {p.active_runs.length > 0 && <ul className="portfolio-run-list">{p.active_runs.map(run =>
      <li key={run.id}><Destination entry={entry} path={`r/${encodeURIComponent(run.id)}`}>
        <code>{run.id}</code><span>{run.status === "waiting_approval" ? "Awaiting approval" : stageName(run.stage || run.status)}</span>
      </Destination></li>)}</ul>}
    {(p.active_run_count ?? 0) > p.active_runs.length && <small>Showing the latest {p.active_runs.length} of {p.active_run_count} active runs.</small>}
    <dl className="project-figures">
      <div><dt>Working seats</dt><dd>{p.working_seats}</dd></div>
      <div><dt>Pending tasks</dt><dd>{p.pending_tasks}</dd></div>
      <div><dt>Blocked tasks</dt><dd data-alert={p.blocked_tasks > 0}>{p.blocked_tasks > 0 ? <Destination entry={entry} path={route + "#task-queue"}>{p.blocked_tasks} ↗</Destination> : 0}</dd></div>
    </dl>
    <footer>
      <Destination className="open-topology" entry={entry} path={route + "#fleet-topology"}>Open Fleet topology <span aria-hidden="true">↗</span></Destination>
      {p.last_result ? <Destination className="last-result" entry={entry} path={`r/${encodeURIComponent(p.last_result.id)}`}>
        Last run · {p.last_result.status.replaceAll("_", " ")}</Destination> : <small>No finished runs</small>}
    </footer>
  </article>;
}

export default function Dashboard() {
  const local = useQuery({ queryKey: ["portfolio"], queryFn: readPortfolio, refetchInterval: 5000, retry: 1 });
  const fleet = useQuery({ queryKey: ["fleet-registry"], queryFn: readFleet, refetchInterval: 5000, retry: 1 });
  const [params, setParams] = useSearchParams();
  const selected = filters.find(value => value === params.get("view")) || "All";
  const query = params.get("q") || "";
  function change(key: string, value: string) {
    const next = new URLSearchParams(params);
    if (!value || value === "All") next.delete(key);
    else next.set(key, value);
    setParams(next, { replace: true });
  }
  const instances = (fleet.data?.instances || []).filter(i => !local.data?.instance_id || i.instance_id !== local.data.instance_id);
  const externalOwners = new Set(instances.flatMap(i => Object.values(i.project_aliases ?? {})));
  const entries: ProjectEntry[] = (local.data?.projects || [])
    .filter(p => p.enabled || !externalOwners.has(p.name)).map(project => ({
    project, instance: instances.length ? (local.data?.instance_id || "Local") : "",
  }));
  for (const i of instances) {
    const base = remoteBase(i.dashboard_url);
    if (base && i.status === "online") {
      for (const project of i.projects || []) entries.push({ project, instance: i.label || i.instance_id, base,
        displayName: i.project_aliases?.[project.name], teamPath: teamPath(i.instance_id, project.name) });
    }
  }
  const visible = entries.filter(({ project: p, instance, displayName }) => {
    const search = ((displayName || p.name) + " " + instance + " " + p.description).toLowerCase().includes(query.trim().toLowerCase());
    return search && (selected === "All" || (selected === "Active" ? p.active_runs.length > 0 : needsAttention(p)));
  }).sort((a, b) => Number(!!b.project.active_runs.length) - Number(!!a.project.active_runs.length)
    || Number(needsAttention(b.project)) - Number(needsAttention(a.project))
    || Number(b.project.enabled) - Number(a.project.enabled) || a.project.name.localeCompare(b.project.name));
  const incomplete = instances.filter(i => i.status === "offline" || !Array.isArray(i.projects));
  const offlineTeams = incomplete.flatMap(i => Object.entries(i.project_aliases || {})
    .map(([profile, label]) => ({ label, path: teamPath(i.instance_id, profile) })));
  const unavailable = offlineTeams.filter(t => selected !== "Active" && t.label.toLowerCase().includes(query.toLowerCase().trim()));
  const counts = [entries.length + offlineTeams.length, entries.reduce((n, {project}) => n + (project.active_run_count ?? project.active_runs.length), 0),
    entries.reduce((n, {project}) => n + project.working_seats, 0), entries.filter(({project}) => needsAttention(project)).length + offlineTeams.length];
  const fetching = local.isFetching || fleet.isFetching;
  return <div className="fleet-page portfolio-page">
    <header className="fleet-page-header"><div><h1>Project dashboard</h1>
      <p>Follow work, approvals and results across projects.</p></div></header>
    <dl className="fleet-counters portfolio-counters">{["Projects", "Active runs", "Working seats", "Projects needing attention"].map((label, i) =>
      <div key={label}><dd>{(local.isPending || local.isError) && !entries.length ? "—" : counts[i]}</dd><dt>{label}</dt></div>)}</dl>
    <section aria-label="Project progress">
      <div className="portfolio-tools">
        <div className="portfolio-filters" role="group" aria-label="Filter projects">{filters.map(filter =>
          <button type="button" key={filter} aria-pressed={filter === selected} onClick={() => change("view", filter)}>{filter}</button>)}</div>
        <input type="search" placeholder="Find a project…" aria-label="Find a project" value={query}
          onChange={e => change("q", e.target.value)} />
        <button className="portfolio-refresh" type="button" disabled={fetching} onClick={() => { void local.refetch(); void fleet.refetch(); }}>
          {fetching ? "Updating…" : "Refresh"}</button>
      </div>
      {(local.isError || fleet.isError) && <p role="status" className="err">Some project data could not be refreshed. Retained results may be out of date.</p>}
      {local.isPending && <p role="status">Loading project progress…</p>}
      <div className="portfolio-grid">{visible.map(entry => <ProjectCard entry={entry} key={JSON.stringify([entry.base ?? "", entry.instance, entry.project.name])} />)}
        {unavailable.map(team => <article className="portfolio-card" key={team.path}>
          <header><h2><Link to={team.path}>{team.label}</Link></h2><span className="project-state">Unavailable</span></header>
          <p>Project progress could not be retrieved from its installation.</p>
          <Link className="open-topology" to={team.path}>Open Fleet topology ↗</Link>
        </article>)}
      </div>
      {!local.isPending && !visible.length && !unavailable.length && <p className="fleet-empty">{entries.length ? "No projects match these filters." : "No project progress available."}</p>}
      {incomplete.some(i => !Object.keys(i.project_aliases || {}).length) && <div className="installation-status"><h2>Installation status</h2>{incomplete.filter(i => !Object.keys(i.project_aliases || {}).length).map(i => {
        const url = remoteBase(i.dashboard_url);
        return <p key={i.instance_id}>{url ? <a href={url}>{i.label || i.instance_id}</a> : i.instance_id}
          <span>{i.status === "offline" ? "Offline · progress unavailable" : "Online · project breakdown unavailable"}</span></p>;
      })}</div>}
    </section>
  </div>;
}
