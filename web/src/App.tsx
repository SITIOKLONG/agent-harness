import { useQuery } from "@tanstack/react-query";
import { BrowserRouter, Link, NavLink, Route, Routes } from "react-router-dom";
import { api } from "./api";
import Library from "./pages/Library";
import Overview from "./pages/Overview";
import Project from "./pages/Project";
import RunDetail from "./pages/RunDetail";

function TopBar() {
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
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
      <nav className="nav">
        <NavLink to="/" end>
          Fleet
        </NavLink>
        {(projects.data ?? []).map((p) => (
          <NavLink key={p.name} to={`/p/${encodeURIComponent(p.name)}`}>
            {p.name}
            {!p.enabled && <span className="off"> off</span>}
          </NavLink>
        ))}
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
            <Route path="/" element={<Overview />} />
            <Route path="/p/:name" element={<Project />} />
            <Route path="/p/:name/library" element={<Library />} />
            <Route path="/r/:id" element={<RunDetail />} />
          </Routes>
        </main>
      </div>
    </BrowserRouter>
  );
}
