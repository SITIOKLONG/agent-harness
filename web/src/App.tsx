import { useQuery } from "@tanstack/react-query";
import { BrowserRouter, Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useParams } from "react-router-dom";
import { api } from "./api";
import Dashboard from "./pages/Dashboard";
import Library from "./pages/Library";
import Overview from "./pages/Overview";
import Project from "./pages/Project";
import RemoteTeam from "./pages/RemoteTeam";
import { readFleet } from "./components/fleetData";
import { teamPath } from "./components/portfolioData";
import RunDetail from "./pages/RunDetail";

function ProjectRoute() {
  const { name = "" } = useParams();
  const { hash } = useLocation();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const fleet = useQuery({ queryKey: ["fleet-registry"], queryFn: readFleet, refetchInterval: 5000 });
  const local = projects.data?.find(p => p.name === name);
  if (local?.enabled) return <Project key={name} />;
  if (projects.isPending || fleet.isPending) return <p role="status">Locating project team…</p>;
  const matches = (fleet.data?.instances ?? []).flatMap(i => Object.entries(i.project_aliases ?? {})
    .filter(([, alias]) => alias === name).map(([profile]) => teamPath(i.instance_id, profile)));
  if (matches.length === 1) return <Navigate replace to={matches[0] + hash} />;
  if (local) return <Project key={name} />;
  return <p role="status">Project team unavailable. <Link to="/">Open dashboard</Link></p>;
}

function TopBar() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  const fleet = useQuery({ queryKey: ["fleet-registry"], queryFn: readFleet, refetchInterval: 5000 });
  const local = projects.data ?? [];
  const remote = (fleet.data?.instances ?? []).flatMap(i =>
    Object.entries(i.project_aliases ?? {}).map(([profile, label]) => ({ label, path: teamPath(i.instance_id, profile) })));
  const options = [
    ...local.filter(p => p.enabled || !remote.some(r => r.label === p.name)).map(p => ({
      label: p.name + (p.enabled ? "" : " · disabled"), path: `/p/${encodeURIComponent(p.name)}`,
    })), ...remote,
  ];
  const health = useQuery({
    queryKey: ["release-health"], queryFn: ({ signal }) => api.releaseHealth(signal),
    refetchInterval: 10000, retry: false,
  });
  const revision = health.data?.release_ref;
  return (
    <header className="topbar">
      <Link to="/" className="brand">
        <span className="logo" aria-hidden="true">
          <svg viewBox="0 0 36 36" width="34" height="34" fill="none">
            <path d="M11 3h14l8 8v14l-8 8H11l-8-8V11z" stroke="var(--gold)" strokeOpacity=".65" />
            <path d="M14 9h8l5 5v8l-5 5h-8l-5-5v-8z" stroke="currentColor" strokeWidth="1.4" />
            <path d="m18 13 5 5-5 5-5-5z" fill="currentColor" />
          </svg>
        </span> agent-harness
      </Link>
      <nav className="nav" aria-label="Main navigation">
        <NavLink to="/" end>Dashboard</NavLink>
        <NavLink to="/fleet">Fleet</NavLink>
        <a href="/rsi-architecture.html">RSI architecture</a>
        <select className="project-switch" aria-label="Open project"
          value={options.find(p => pathname === p.path || pathname.startsWith(p.path + "/"))?.path ?? ""}
          onChange={e => { if (e.target.value) navigate(e.target.value + "#fleet-topology"); }}>
          <option value="">Open project…</option>
          {options.map(p => <option value={p.path} key={p.path}>{p.label}</option>)}
        </select>
      </nav>
      {revision && /^[0-9a-f]{40}$/.test(revision) && !health.isError && <div className="top-right">
        <span className="version" title={revision} aria-label={`Serving commit ${revision}`}>{revision.slice(0, 12)}</span>
      </div>}
    </header>
  );
}

export default function App() {
  return (
    <BrowserRouter>
      <div className="shell">
        <TopBar />
        <main>
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/fleet" element={<Overview />} />
            <Route path="/p/:name" element={<ProjectRoute />} />
            <Route path="/teams/:instance/:profile" element={<RemoteTeam />} />
            <Route path="/p/:name/library" element={<Library />} />
            <Route path="/r/:id" element={<RunDetail />} />
          </Routes>
        </main>
      </div>
    </BrowserRouter>
  );
}
