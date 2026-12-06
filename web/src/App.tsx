import { useQuery } from "@tanstack/react-query";
import { BrowserRouter, Link, NavLink, Route, Routes } from "react-router-dom";
import { api } from "./api";
import Library from "./pages/Library";
import Overview from "./pages/Overview";
import Project from "./pages/Project";
import RunDetail from "./pages/RunDetail";

function TopBar() {
  const projects = useQuery({ queryKey: ["projects"], queryFn: api.projects });
  return (
    <header className="topbar">
      <Link to="/" className="brand">
        <span className="logo">◈</span> agent-harness
      </Link>
      <nav className="nav">
        <NavLink to="/" end>
          Fleet
        </NavLink>
        {(projects.data ?? []).map((p) => (
          <NavLink key={p.name} to={`/p/${p.name}`}>
            {p.name}
            {!p.enabled && <span className="off"> off</span>}
          </NavLink>
        ))}
      </nav>
      <div className="top-right">
        <span className="version">v3</span>
      </div>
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
